"""Monthly GPT selection for the review agent only. Star scoring keeps its own config."""
import asyncio
import logging
import os
import re
import sqlite3
import threading
from contextlib import asynccontextmanager, closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

DEFAULT_MODEL = "gpt-6.3-astra"
BEIJING = timezone(timedelta(hours=8))
NAME = re.compile(r"gpt-(\d{1,3})(?:\.(\d{1,3}))?(?:-(astra|sol|luna|terra))?")
log = logging.getLogger(__name__)


def provider():
    if os.getenv("WUYU_REVIEW_ORIGIN"):
        from .llm_analysis import load_config
        return load_config()
    from .portal_star_config import star_settings
    return star_settings()


def completed(payload):
    return asyncio.run(async_completed(payload))


async def async_completed(payload):
    cfg = provider()
    async with httpx.AsyncClient(timeout=httpx.Timeout(120, connect=12), trust_env=False) as cli:
        async with cli.stream("POST", cfg["base_url"].rstrip("/") + "/responses",
                        headers={"Authorization": "Bearer " + cfg["api_key"]}, json=payload) as response:
            response.raise_for_status()
            import json
            async for line in response.aiter_lines():
                if not line.startswith("data:") or line[5:].strip() == "[DONE]":
                    continue
                event = json.loads(line[5:])
                if event["type"] == "response.completed":
                    result = event["response"]
                    if result["status"] == "completed" and result["model"] == payload["model"]:
                        return result["output"]
                    break
    raise ValueError("Incomplete response or unexpected model")


def available():
    cfg = provider()
    with httpx.Client(timeout=20, trust_env=False) as cli:
        resp = cli.get(cfg["base_url"].rstrip("/") + "/models",
                       headers={"Authorization": "Bearer " + cfg["api_key"]})
        resp.raise_for_status()
        ids = [r["id"] for r in resp.json()["data"] if NAME.fullmatch(r["id"])]
        if not ids:
            raise ValueError("No matching GPT versions")
        return ids


def rank(model):
    match = NAME.fullmatch(model)
    return int(match[1]), int(match[2] or 0)


def candidates(ids, current):
    eligible = {m for m in ids if NAME.fullmatch(m) and rank(m) > rank(current)}
    return sorted(eligible, key=lambda m: (rank(m), m.endswith("-astra"), m), reverse=True)


def probe(model):
    """No customer content, store identifiers or side effects."""
    import json
    from .portal63_skill import DEFAULT, compose, rewrite
    schema = dict(type="object", properties={"rows": dict(type="array", items=dict(type="string")),
                  "new_topics": dict(type="array", items=dict(type="string"))},
                  required=["rows", "new_topics"], additionalProperties=False)
    tools = [dict(type="function", name="save_results", description="保存两条模拟评价的判断",
                  parameters=schema, strict=True)]
    output = completed(dict(model=model, store=False, stream=True, reasoning={"effort":"low"},
                            tools=tools, tool_choice="auto", parallel_tool_calls=False,
                            input='调用 save_results 保存两条测试结果，rows 为 ["1A@P","2A@N"]，new_topics 为空数组。'))
    calls = [x for x in output if x.get("type") == "function_call"]
    if (len(calls) != 1 or calls[0]["name"] != "save_results" or not calls[0].get("call_id")
            or json.loads(calls[0]["arguments"]) != {"rows":["1A@P","2A@N"],"new_topics":[]}):
        raise ValueError("Review tool probe failed")
    base = DEFAULT.read_text(encoding="utf8")
    answer = rewrite(base, "把排队等位过久和上菜过慢分为两个独立的服务主题。", model=model)
    if compose(answer, base) == base or not 1 <= len(answer["summary"].strip()) <= 100:
        raise ValueError("Skill probe failed")


class ReviewModels:
    def __init__(self, storage):
        self.path = Path(storage) / "review-model" / "schedule.db"

    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE IF NOT EXISTS checks (cycle TEXT PRIMARY KEY, started INTEGER, "
                   "attempt INTEGER, state TEXT, previous TEXT, selected TEXT, outcome TEXT)")
        return db

    @staticmethod
    def active(db):
        row = db.execute("SELECT selected FROM checks WHERE state='done' ORDER BY cycle DESC LIMIT 1").fetchone()
        return row[0] if row else DEFAULT_MODEL

    def current(self):
        with closing(self.connect()) as db:
            return self.active(db)

    def check(self, now=None):
        now = (now or datetime.now(BEIJING)).astimezone(BEIJING)
        due = now.replace(day=15, hour=3, minute=0, second=0, microsecond=0)
        if now < due:
            return
        cycle, stamp = due.strftime("%Y-%m"), int(now.timestamp())
        # A durable claim prevents two web workers or a restart from upgrading twice.
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT * FROM checks WHERE cycle=?", (cycle,)).fetchone()
            if old and (old["state"] == "done" or old["attempt"] >= 3 or stamp - old["started"] < 3600):
                return
            current = self.active(db)
            attempt = old["attempt"] + 1 if old else 1
            db.execute("INSERT OR REPLACE INTO checks VALUES(?,?,?,?,?,?,?)",
                       (cycle, stamp, attempt, "checking", current, current, "pending"))
        selected, state, outcome = current, "done", "current"
        try:
            choices = candidates(available(), current)
            if choices:
                for candidate in choices:
                    try:
                        probe(candidate)
                    except Exception:
                        log.warning("Review compatibility check failed for %s", candidate)
                        continue
                    selected, outcome = candidate, "updated"
                    break
                else:
                    state, outcome = "failed", "incompatible"
        except Exception:
            state, outcome = "failed", "catalog_unavailable"
        with closing(self.connect()) as db, db:
            db.execute("UPDATE checks SET selected=?,state=?,outcome=? WHERE cycle=? AND attempt=?",
                       (selected, state, outcome, cycle, attempt))
        log.info("Monthly review check %s %s %s", cycle, selected, outcome)

    @asynccontextmanager
    async def lifespan(self, app):
        stop = threading.Event()

        def watch():
            while not stop.is_set():
                try:
                    self.check()
                except Exception:
                    log.exception("Review schedule unavailable")
                stop.wait(60)
        thread = threading.Thread(target=watch, name="monthly-review-model", daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop.set()
