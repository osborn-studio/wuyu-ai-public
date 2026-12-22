"""Use the existing desktop provider only for the local portal's star model."""

import json
import os
from pathlib import Path
from urllib.parse import urlsplit


def desktop_portal(storage):
    base = Path(__file__).resolve().parents[2]
    return (
        Path(storage).resolve() == (base / "local-data/reviews").resolve()
        or os.getenv("WUYU_LOCAL_REVIEW63") == "1"
    )


def star_settings():
    """Keep explicit review configuration authoritative. Never persist a key."""
    storage = os.getenv("REVIEWS_STORAGE")
    if not storage or not desktop_portal(storage) or not os.getenv("LOCALAPPDATA"):
        raise ValueError("Local portal is not enabled")
    path = Path(os.environ["LOCALAPPDATA"]) / "WuyuEmployeeLive/provider.local.json"
    settings = json.loads(path.read_text(encoding="utf-8"))
    url = settings["base_url"].strip().rstrip("/")
    parsed = urlsplit(url)
    if (
        not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.scheme != "https"
    ):
        raise ValueError("Invalid local provider")
    return dict(
        api_key=settings["api_key"],
        base_url=url,
        model=os.getenv("WUYU_STAR_MODEL", "gpt-6.1-sol"),
    )
