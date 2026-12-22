"""One isolated worker per portal job, using the local 14-sheet engine."""

# ruff: noqa: E402 -- configure the isolated worker import path first.
import sys
import shutil
import time
import traceback
from pathlib import Path

ENGINE = Path(__file__).resolve().parent
if __name__ == "__main__":
    sys.path.insert(0, str(ENGINE))
    sys.path.insert(1, sys.argv[1])
from common import provider, MODEL, Blocked, read, write, digest, sources
from workflow import Context, skill_hash
from tools import excel
from app.reviews import limited, analysis_worker as aw
from app.reviews.presentation import parent_theme
from judge import process
from metrics import calculate_metrics

AGENT_VERSION = "agent-v3"
AGENT_VERSIONS = {"agent-v1", "agent-v2", AGENT_VERSION}


def prepare(root, inp):
    if not (root / "task.json").exists():
        folder = root / "skills/reviews"
        folder.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ENGINE / "SKILL.md", folder / "SKILL.md")
        write(
            root / "task.json",
            dict(
                inputs=[inp["sha"]],
                month=inp["month"],
                profile="reviews",
                model=MODEL,
                skill_hash=skill_hash(folder),
                calls=0,
                events=[],
                issues=[],
                artifacts={},
                workflow=AGENT_VERSION,
            ),
        )
    ctx = Context(root)
    ctx.inspect_file()
    ctx.load_skill()
    if (
        ctx.task["month"] != inp["month"]
        or ctx.task["inputs"] != [inp["sha"]]
        or ctx.task["model"] != MODEL
    ):
        raise Blocked("任务信息已变更，请重新上传。")
    excel.read_excel(ctx)
    excel.query_data(ctx)
    files = {f.name: sources.file_hash(f) for f in ENGINE.glob("*.py")}
    if ctx.task.get("workflow") in AGENT_VERSIONS:
        files.update(
            {
                "review_agent/" + f.name: sources.file_hash(f)
                for f in (ENGINE / "review_agent").glob("*.py")
            }
        )
        if ctx.task["workflow"] == AGENT_VERSION:
            from review_agent.stores import bind_stores, PLANNER

            files["star-layout.json"] = bind_stores(ctx)
            files["planner"] = sources.file_hash(PLANNER)
    elif "workflow" in ctx.task:
        raise Blocked("任务版本不受支持，请新建分析。")

    def revision(hashes):
        return digest([inp, ctx.task["skill_hash"], MODEL, hashes])

    ctx.fingerprint = revision(files)
    # Previously confirmed jobs keep their roster, pagination and accepted answers.
    # Only exact source revisions can replay a prior fingerprint.
    if ctx.task.get("workflow") != AGENT_VERSION and (root / "draft.json").exists():
        prior = read(root / "draft.json")["revision"]
        compat = read(ENGINE / "agent-compat.json")
        version = ctx.task.get("workflow", "legacy")
        expected = compat["current"]
        if version == "legacy":
            expected = {k: v for k, v in expected.items() if "/" not in k}
        if files == expected:
            for old in compat[version]:
                if revision(old) == prior:
                    ctx.fingerprint = prior
                    break
    return ctx


def suggest(ctx, inp):
    product = inp["product"]
    brands = {}
    evidence = {}
    for brand in sorted({r["品牌"] for r in ctx.source.reviews}):
        rows = [r for r in ctx.source.reviews if r["品牌"] == brand]
        # The legacy alias extractor filters to its default brand; scope the input first.
        suggestions = limited.candidates(
            [{**r, "品牌": "示例甲店"} for r in rows], [product], product
        )
        texts = [limited.natural(r["评价原文"], [product]) for r in rows]
        evidence[brand] = texts
        words = []
        for item in suggestions["candidates"]:
            term = item["term"]
            if not 2 <= len(term) <= 40 or term in (
                "限定",
                "新品",
                "好吃",
                "难吃",
                "海鲜",
                "期间限定",
            ):
                continue
            matches = [(text, r) for text, r in zip(texts, rows) if term in text]
            if not matches:
                continue
            text, r = min(matches, key=lambda t: len(t[0]))
            j = text.index(term)
            words.append(
                dict(
                    term=term,
                    count=len(matches),
                    row=r["原始行号"],
                    example=text[max(0, j - 32) : j + len(term) + 32],
                )
            )
        brands[brand] = dict(count=len(rows), words=words[:5])
    draft = dict(
        product=product, month=inp["month"], brands=brands, revision=ctx.fingerprint
    )
    write(ctx.root / "evidence.json", evidence)
    write(ctx.root / "draft.json", draft)


def run(root, phase):
    def status(state, message, **kw):
        data = read(root / "status.json")
        data.update(status=state, message=message, updated=time.time(), **kw)
        write(root / "status.json", data)

    try:
        inp = read(root / "input.json")
        status("preparing", "正在本地导入、核对点评原件。")
        ctx = prepare(root, inp)
        if phase == "draft":
            if (root / "confirmed.json").exists():
                raise Blocked("任务已经确认。")
            suggest(ctx, inp)
            plan = {"engine": "legacy"}
            if ctx.task.get("workflow") in AGENT_VERSIONS:
                from review_agent.protocol import split_pages, page_policy

                limit, chars = page_policy(ctx.task)
                plan = dict(
                    engine="agent",
                    page_limit=limit,
                    planned_pages=sum(
                        1 for _ in split_pages(ctx.source.reviews, {}, limit, chars)
                    ),
                )
            status(
                "draft",
                "请核对本月品牌和限定关键词。此时尚未发起模型请求。",
                calls=0,
                total=len(ctx.source.reviews),
                **plan,
            )
            return
        if phase != "run" or not (root / "confirmed.json").exists():
            raise Blocked("须先由负责人确认关键词。")
        draft = read(root / "draft.json")
        config = read(root / "confirmed.json")
        if not (
            config.get("revision") == draft["revision"] == ctx.fingerprint
            and config["product"] == inp["product"]
            and config["brand"] in draft["brands"]
            and config.get("confirmed") is True
            and not config.get("skip")
            and config["selection_mode"] == "confirmed_keywords"
        ):
            raise Blocked("原件或确认口径发生变化，请新建任务重新确认。")
        ctx.config = limited.validate_config(config, inp["month"])
        ctx.fingerprint = digest([ctx.fingerprint, ctx.config])
        if ctx.task.get("workflow") in AGENT_VERSIONS:
            from review_agent.runner import ReviewAgent

            ReviewAgent(ctx, status).run()
            return
        provider()
        flags = process(ctx, status)
        status("running", "正在汇总全部批次并校验 14 张表。", issues=flags)
        ctx.mapping_topics = {
            (r["品牌"], o["category"], o["theme"]): (parent_theme(o["theme"]), 0)
            for r in ctx.source.reviews
            for o in ctx.checked[r["评价ID"]]["topics"]
        }
        calculate_metrics(ctx)
        meta = read(root / "metrics.json")
        stats = meta["limited_stats"]
        if (
            stats["included_count"] != len(ctx.selected)
            or stats["pending_count"]
            or stats.get("skipped", False)
        ):
            raise Blocked("期间限定条数未通过对账。")
        overall = read(root / "analysis.json")["limited_overall"]
        labels = {k: sum(r[k] for r in overall) for k in ("好评", "中立", "差评")}
        if sum(labels.values()) != len(ctx.selected) or stats["included_count"] != len(
            ctx.selected
        ):
            raise Blocked("限定产品三类情感合计与命中量不一致。")
        excel.build_workbook(ctx)
        excel.verify_result(ctx)
        if len(aw.sheets_for(ctx.config)) != 14:
            raise Blocked("限定页签未通过校验。")
        ctx.publish()
        status(
            "done",
            "14 张表已通过文件与条数校验。请核对语义结果。",
            files=ctx.delivery,
            labels=labels,
            calls=read(root / "task.json")["calls"],
            issues=flags,
            matched=len(ctx.selected),
            sheets=14,
        )
    except Exception as exc:
        info = [
            (Path(f.filename).name, f.lineno)
            for f in traceback.extract_tb(exc.__traceback__)[-6:]
        ]
        write(root / "error.json", dict(kind=type(exc).__name__, frames=info))
        msg = (
            str(exc)[:160]
            if isinstance(exc, Blocked)
            else "处理异常，已保存诊断记录。请核对月份、原件及本地运行环境。"
        )
        status("failed", msg)


if __name__ == "__main__":
    run(Path(sys.argv[2]), sys.argv[3])
