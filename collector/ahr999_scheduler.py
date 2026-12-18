from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from collector.ahr999_collector import ahr999_config, collect_ahr999
from db.models import get_db, load_config
from db.timezone import now_datetime


META_LAST_RUN_KEY = "ahr999_scheduler_last_run_key"


def parse_collect_time(text: str) -> tuple[int, int]:
    parts = text.strip().split(":")
    return int(parts[0]), int(parts[1]) if len(parts) > 1 else 0


def scheduled_run_key(config) -> str | None:
    cfg = ahr999_config(config)
    if not cfg.get("enabled", True):
        return None
    hour, minute = parse_collect_time(str(cfg.get("collect_daily_at", "08:10")))
    now = now_datetime()
    if now.hour != hour or now.minute != minute:
        return None
    return f"{now.date().isoformat()}|{hour:02d}:{minute:02d}"


def should_collect_now(config_path: Path | None = None, *, force: bool = False) -> tuple[bool, str | None]:
    config = load_config(config_path)
    key = scheduled_run_key(config)
    if force:
        key = key or f"{now_datetime().date().isoformat()}|force"
        return True, key
    if key is None:
        return False, None
    db = get_db(config)
    with db.connect() as conn:
        last = conn.execute(
            "SELECT value FROM app_meta WHERE key = ?",
            (META_LAST_RUN_KEY,),
        ).fetchone()
    if last and last["value"] == key:
        return False, key
    return True, key


def run_scheduled_collect(config_path: Path | None = None, *, force: bool = False) -> dict:
    config = load_config(config_path)
    ok, key = should_collect_now(config_path, force=force)
    if not ok:
        return {"ran": False}
    stats = collect_ahr999(config_path)
    if key:
        db = get_db(config)
        with db.connect() as conn:
            conn.execute(
                """
                INSERT INTO app_meta (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (META_LAST_RUN_KEY, key),
            )
    return {"ran": True, **stats}


def run_scheduler_loop(config_path: Path | None = None) -> None:
    config = load_config(config_path)
    cfg = ahr999_config(config)
    print(
        f"[ahr999_scheduler] Started, collect at {cfg.get('collect_daily_at', '08:10')} UTC+8 "
        f"(enabled={cfg.get('enabled', True)})"
    )
    while True:
        try:
            result = run_scheduled_collect(config_path)
            if result.get("ran"):
                print(f"[ahr999_scheduler] Collected: {result}")
        except Exception as exc:
            print(f"[ahr999_scheduler] Error: {exc}", file=sys.stderr)
        time.sleep(60)


def main() -> None:
    parser = argparse.ArgumentParser(description="Daily AHR999 collection scheduler")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    if args.once or args.force:
        result = run_scheduled_collect(args.config, force=args.force or args.once)
        print(result)
    else:
        run_scheduler_loop(args.config)


if __name__ == "__main__":
    main()
