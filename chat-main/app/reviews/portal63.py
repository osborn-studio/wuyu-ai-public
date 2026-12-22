"""Monthly review portal. Keep the original V1 jobs and payroll routes independent."""

import hashlib
import json
import os
import re
import secrets
import subprocess
import threading
import time
import sys
from .portal63_skill import Skills, mount_skill, MODEL
from pathlib import Path
from urllib.parse import urlsplit
from fastapi import APIRouter, HTTPException, Request, UploadFile, File, Form
from fastapi.responses import FileResponse, JSONResponse
from .workbook import valid_month, validate_archive, ReviewInputError

ENGINE = Path(__file__).with_name("portal63_engine") / "worker.py"
LOCK = threading.RLock()
SERIAL = threading.Lock()
ACTIVE = set()


def read(f):
    return json.loads(f.read_text(encoding="utf8"))


def save(f, obj):
    tmp = f.with_suffix(".part")
    tmp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf8")
    os.replace(tmp, f)


def guard(req):
    origin = req.headers.get("origin")
    server = os.getenv("WUYU_REVIEW_ORIGIN")
    if server:
        if (req.headers.get("host") != urlsplit(server).netloc
                or (origin and origin != server)
                or (req.method not in ("GET", "HEAD") and not origin)):
            raise HTTPException(403, "请从物语门户操作。")
    if (
        (not server and req.url.hostname not in ("localhost", "127.0.0.1", "::1", "testserver"))
        or req.headers.get("sec-fetch-site") == "cross-site"
        or (origin and urlsplit(origin).netloc != req.headers.get("host"))
    ):
        raise HTTPException(403, "仅限门户同源操作。")


def runtime():
    if os.getenv("WUYU_REVIEW_ORIGIN"):
        base = Path(__file__).with_name("portal63_runtime")
        if not (base / "common.py").is_file() or not ENGINE.is_file():
            raise HTTPException(503, "点评运行环境缺失。")
        return base, Path(sys.executable)
    base = Path(
        os.getenv(
            "WUYU_63_RUNTIME",
            str(Path.home() / "Documents/ChatGPT/代码学习/wuyu-employee-v2"),
        )
    ).resolve()
    lab = Path(
        os.getenv("WUYU_LAB_PATH", str(base.parents[1] / "物语/wuyu-reviews-lab2"))
    ).resolve()
    py = lab / ".venv/Scripts/python.exe"
    if not all(
        x.is_file()
        for x in (py, base / "common.py", lab / "dependencies/node.exe", ENGINE)
    ):
        raise HTTPException(503, "本地点评运行环境缺失，请检查物语运行目录。")
    return base, py


def public(root):
    state = read(root / "status.json")
    if state["status"] in ("queued", "preparing", "running") and root not in ACTIVE:
        return {
            **state,
            "status": "failed",
            "message": "程序曾中断，可继续已确认的任务。",
        }
    return state


# Each launch owns one worker. A queued job can be withdrawn and resumed
# before its original thread acquires SERIAL, so compare the launch identity.
RUNS = {}


def launch(root, phase):
    run = {"process": None}
    with LOCK:
        if root in ACTIVE:
            return
        old = read(root / "status.json")
        save(root / "status.json", dict(old, status="queued", message="已排队，等待点评处理。"))
        RUNS[root] = run
        ACTIVE.add(root)

    def work():
        failed = True
        try:
            with SERIAL:
                base, py = runtime()
                with LOCK:
                    if RUNS.get(root) is not run:
                        return
                    process = subprocess.Popen(
                        [str(py), "-E", "-s", "-B", "-X", "utf8", "-u",
                         str(Path(__file__).with_name("portal63_dispatch.py")),
                         str(base), str(root), phase],
                        cwd=ENGINE.parent, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    run["process"] = process
                failed = process.wait() != 0
        finally:
            with LOCK:
                if RUNS.get(root) is run:
                    RUNS.pop(root)
                    ACTIVE.discard(root)
                    state = read(root / "status.json")
                    if failed or state["status"] not in ("draft", "done", "failed"):
                        save(root / "status.json", dict(state, status="failed",
                             message="任务未完成，请检查运行环境后重试。"))

    threading.Thread(target=work, name="review63-" + root.name[:6], daemon=True).start()


def interrupt(root, action):
    with LOCK:
        state = read(root / "status.json")
        run = RUNS.get(root)
        if state["status"] == action:
            return
        if not (action == "terminated" and state["status"] in ("paused", "failed", "draft")):
            if not run or state["status"] not in ("queued", "preparing", "running"):
                raise HTTPException(409, "任务状态已变化，请刷新后查看。")
        process = run and run["process"]
        if process is not None:
            # A published result must never be overwritten by a late stop request.
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)
            state = read(root / "status.json")
            if state["status"] == "done":
                raise HTTPException(409, "任务已经完成。")
        RUNS.pop(root, None)
        ACTIVE.discard(root)
        now = time.time()
        if state["status"] == "running" and state.get("updated"):
            state["elapsed"] = round(state.get("elapsed", 0) + max(0, now - state["updated"]), 1)
        # The worker commits pages atomically. Resume replays only validated pages.
        save(root / "status.json", dict(state, status=action, updated=now,
             message="已暂停，已保存分析进度。" if action == "paused" else "已终止，可用原文件重新分析。"))


def build_router(storage):
    skills = Skills(storage)
    api = APIRouter(prefix="/api/reviews/local63", lifespan=skills.models.lifespan)
    rootdir = Path(storage) / "employee63"
    mount_skill(api, skills, guard)

    def locate(key, req):
        guard(req)
        if not re.fullmatch("[a-f0-9]{32}", key):
            raise HTTPException(404)
        root = rootdir / key
        if (
            not (root / "input.json").is_file()
            or read(root / "input.json")["owner"]
            != hashlib.sha256(req.cookies.get("wuyu_review63", "").encode()).hexdigest()
        ):
            raise HTTPException(404, "当前浏览器找不到这项任务。")
        return root

    @api.post("/draft", status_code=202)
    def upload(
        request: Request,
        month: str = Form(...),
        product: str = Form(...),
        file: UploadFile = File(...),
        skill_generation: int | None = Form(None),
    ):
        guard(request)
        runtime()
        product = product.strip()
        try:
            valid_month(month)
        except ReviewInputError:
            raise HTTPException(422, "请核对文件月份。")
        if (
            not 2 <= len(product) <= 60
            or re.search(r"[\x00-\x1f]", product)
            or product[0] in "=+@-"
        ):
            raise HTTPException(422, "请填写负责人指定的产品名称（2 至 60 字）。")
        raw = file.file.read(32 * 1024 * 1024 + 1)
        if (
            not (file.filename or "").lower().endswith(".xlsx")
            or not 0 < len(raw) <= 32 * 1024 * 1024
        ):
            raise HTTPException(422, "请选择不超过 32 MiB 的点评原件 .xlsx。")
        return create_draft(request, month, product, raw, skill_generation)

    def create_draft(request, month, product, raw, expected):
        key = secrets.token_hex(16)
        owner = request.cookies.get("wuyu_review63") or secrets.token_hex(24)
        root = rootdir / key
        (root / "inbound").mkdir(parents=True)
        sha = hashlib.sha256(raw).hexdigest()
        f = root / "inbound" / (sha + ".xlsx")
        f.write_bytes(raw)
        try:
            validate_archive(f)
        except Exception:
            f.unlink(missing_ok=True)
            raise HTTPException(422, "无法打开原件，请核对 Excel 文件格式。")
        save(
            root / "input.json",
            dict(
                owner=hashlib.sha256(owner.encode()).hexdigest(),
                month=month,
                product=product,
                sha=sha,
            ),
        )
        model = skills.models.current()
        try:
            version = skills.freeze(root, sha, month, model, expected)
        except HTTPException:
            f.unlink(missing_ok=True)
            (root / "input.json").unlink(missing_ok=True)
            (root / "inbound").rmdir()
            root.rmdir()
            raise
        save(
            root / "status.json",
            dict(
                id=key,
                skill_version=version,
                status="queued",
                month=month,
                product=product,
                model=model,
                engine="agent",
            ),
        )
        launch(root, "draft")
        reply = JSONResponse({"id": key}, status_code=202)
        reply.set_cookie(
            "wuyu_review63",
            owner,
            httponly=True,
            samesite="strict",
            max_age=60 * 86400,
            path="/api/reviews/local63",
        )
        return reply

    @api.post("/{key}/reuse", status_code=202)
    def reuse(key: str, request: Request, skill_generation: int | None = None):
        # Only the same browser can reuse a verified original. The new job has
        # no inherited confirmation, answers, output files or execution state.
        old = locate(key, request)
        with LOCK:
            if old in ACTIVE or public(old)["status"] not in (
                "failed",
                "terminated",
                "done",
                "draft",
            ):
                raise HTTPException(409, "请等待原任务停止或完成。")
            inp = read(old / "input.json")
        sha = inp["sha"]
        if not re.fullmatch("[a-f0-9]{64}", sha):
            raise HTTPException(409, "原件标识无效，请重新上传。")
        path = old / "inbound" / (sha + ".xlsx")
        if not path.is_file() or not 0 < path.stat().st_size <= 32 * 1024 * 1024:
            raise HTTPException(409, "找不到原件，请重新上传。")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != sha:
            raise HTTPException(409, "原件校验失败，请重新上传。")
        runtime()
        return create_draft(request, inp["month"], inp["product"], raw, skill_generation)

    @api.get("/{key}")
    def get(key: str, request: Request):
        root = locate(key, request)
        with LOCK:
            st = public(root)
            st["can_reuse"] = root not in ACTIVE and st["status"] in (
                "failed",
                "terminated",
                "done",
                "draft",
            )
            st["confirmed"] = (root / "confirmed.json").exists()
            if st["status"] == "draft":
                st["latest_skill_version"] = skills.read()["version"]
                st["draft"] = read(root / "draft.json")
            if st["confirmed"]:
                c = read(root / "confirmed.json")
                st.update(brand=c["brand"], terms=c["terms"])
            return JSONResponse(st, headers={"Cache-Control": "no-store"})

    @api.post("/{key}/confirm", status_code=202)
    def confirm(key: str, request: Request, body: dict):
        root = locate(key, request)
        with LOCK:
            if (
                public(root)["status"] != "draft"
                or (root / "confirmed.json").exists()
                or root in ACTIVE
            ):
                raise HTTPException(409, "任务已提交或尚未生成候选，请刷新状态。")
            draft = read(root / "draft.json")
            brand = body.get("brand")
            terms = body.get("terms")
            if body.get("confirmed") is not True:
                raise HTTPException(422, "请确认本月品牌、产品和关键词。")
            if (
                body.get("revision") != draft["revision"]
                or not isinstance(brand, str)
                or brand not in draft["brands"]
            ):
                raise HTTPException(422, "请重新核对当前原件和所属品牌。")
            if (
                not isinstance(terms, list)
                or not 1 <= len(terms) <= 5
                or not all(
                    isinstance(t, str)
                    and 2 <= len(t.strip()) <= 40
                    and not re.search(r"[\x00-\x1f]", t)
                    and t.strip()
                    not in ("新品", "限定", "好吃", "难吃", "海鲜", "期间限定")
                    for t in terms
                )
            ):
                raise HTTPException(
                    422, "请确认 1 至 5 个具体关键词，每词 2 至 40 字，不使用泛词。"
                )
            terms = list(dict.fromkeys(t.strip() for t in terms))
            words = read(root / "evidence.json")[brand]
            counts = [sum(t in text for text in words) for t in terms]
            if not all(counts):
                raise HTTPException(422, "有关键词在该品牌当月原文中未命中，请调整。")
            save(
                root / "confirmed.json",
                dict(
                    confirmed=True,
                    revision=draft["revision"],
                    brand=brand,
                    product=draft["product"],
                    terms=terms,
                    confirmed_at=time.time(),
                    selection_mode="confirmed_keywords",
                ),
            )
            launch(root, "run")
        return {"id": key}

    @api.post("/{key}/pause")
    def pause(key: str, request: Request):
        interrupt(locate(key, request), "paused")
        return {"status": "paused"}

    @api.post("/{key}/terminate")
    def terminate(key: str, request: Request):
        interrupt(locate(key, request), "terminated")
        return {"status": "terminated"}

    @api.post("/{key}/resume", status_code=202)
    def resume(key: str, request: Request):
        root = locate(key, request)
        with LOCK:
            if public(root)["status"] not in ("paused", "failed") or root in ACTIVE:
                raise HTTPException(409, "当前任务不需要恢复。")
            launch(root, "run" if (root / "confirmed.json").exists() else "draft")
        return {"id": key}

    @api.get("/{key}/download/{kind}")
    def download(key: str, kind: str, request: Request):
        root = locate(key, request)
        st = public(root)
        if st["status"] != "done" or kind != "report" or kind not in st["files"]:
            raise HTTPException(404)
        f = root / "output" / st["files"][kind]["name"]
        if (
            not f.is_file()
            or hashlib.sha256(f.read_bytes()).hexdigest() != st["files"][kind]["sha256"]
        ):
            raise HTTPException(409, "文件完整性校验未通过。")
        return FileResponse(f, filename=f.name, headers={"Cache-Control": "no-store"})

    return api
