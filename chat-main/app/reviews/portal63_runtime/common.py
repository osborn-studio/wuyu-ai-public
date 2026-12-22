"""Runtime for the isolated Linux review worker. Uses the portal provider read-only."""
import hashlib
import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path

SOURCE = Path(os.getenv("WUYU_REVIEW_SOURCE", Path(__file__).resolve().parents[3]))
sys.path.insert(0, str(SOURCE))
from app.reviews import review_sources as sources

NODE = shutil.which("node")
MODEL = "gpt-6.3-astra"
VERSION = "2.0.0"
LOCK = threading.RLock()


class Blocked(Exception):
    """Sanitized error that can be displayed in the portal."""


def read(path):
    for i in range(6):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except PermissionError:
            if i == 5:
                raise
            time.sleep(0.02 * 2**i)


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with LOCK:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(data, ensure_ascii=False, default=str, allow_nan=False), encoding="utf-8"
        )
        for i in range(6):
            try:
                tmp.replace(path)
                return
            except PermissionError:
                if i == 5:
                    raise
                time.sleep(0.02 * 2**i)


def digest(data):
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, ensure_ascii=False, default=str).encode()
    ).hexdigest()


def update(root, event=None, **changes):
    with LOCK:
        t = read(root / "task.json")
        t.update(changes, updated=time.time())
        if event:
            t["events"] = (t["events"] + [{"time": time.time(), "message": event}])[-100:]
        write(root / "task.json", t)
        return t



def provider():
    from app.reviews.llm_analysis import load_config
    cfg = load_config()
    return cfg["base_url"].rstrip("/"), cfg["api_key"]


def child_env():
    return {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "TIKTOKEN_CACHE_DIR") if k in os.environ}
