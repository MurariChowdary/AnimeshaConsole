"""The settings Animesha Manager (service/AnimeshaManager.cs) shows and saves.

    python -m src.edge_settings get           JSON: the settings, secrets masked
    python -m src.edge_settings set < json    save {"settings": {...}, "console_password": "..."}

The manager is a small Windows app with no SQLite library, so it asks this
instead of opening config.db itself. Same rules as the web console's Settings:
secrets leave masked (config_store.MASK) and a mask sent back means "unchanged";
only the keys below can be written; the console password is stored only as its
salted hash. A running console picks the changes up by itself -- the relay and
site name at once, the Stock2Track switch within 30 s (site_api.scheduler_loop).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config_store import ConfigStore
from .site_api import hash_password

REPO = Path(__file__).resolve().parent.parent
EDITABLE = (
    "site.name", "site.open_time", "site.close_time",
    "s2t.enabled", "s2t.url", "s2t.device_id", "s2t.api_key",
    "s2t.sync_goods", "s2t.sync_visitors", "s2t.sync_attendance",
    "relay.enabled", "relay.url", "relay.site", "relay.key",
    "belt.remote_sessions",
)


def get(config: ConfigStore) -> dict:
    values = config.settings()
    return {"settings": {key: values.get(key, "") for key in EDITABLE},
            "console_password_set": bool(config.setting("console.password")),
            "cameras": len(config.cameras())}


def put(config: ConfigStore, payload: dict) -> dict:
    changes = {key: str(value) for key, value in (payload.get("settings") or {}).items() if key in EDITABLE}
    ignored = sorted(set(payload.get("settings") or {}) - set(changes))
    if "console_password" in payload:
        new = str(payload["console_password"] or "")
        if new and len(new) < 6:
            return {"ok": False, "error": "Use at least 6 characters for the console password."}
        changes["console.password"] = hash_password(new) if new else ""
    config.save_settings(changes)
    return {"ok": True, "saved": sorted(changes), "ignored": ignored}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read or save the settings Animesha Manager edits.")
    parser.add_argument("action", choices=("get", "set"))
    parser.add_argument("--config-db", default=str(REPO / "data" / "config.db"))
    args = parser.parse_args(argv)
    config = ConfigStore(args.config_db)
    try:
        if args.action == "get":
            result = get(config)
        else:
            try:
                # Bytes, decoded as UTF-8: Windows would otherwise read the pipe in
                # the ANSI code page, and the "••••" mask would stop matching MASK.
                payload = json.loads(sys.stdin.buffer.read().decode("utf-8-sig") or "{}")
            except ValueError:
                payload = None
            result = put(config, payload) if isinstance(payload, dict) else {"ok": False, "error": "not JSON"}
    finally:
        config.close()
    print(json.dumps(result))
    return 0 if result.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
