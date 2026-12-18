from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from collector.log import get_logger
from db.models import get_db, load_config
from db.repositories import ahr999 as ahr999_repo
from db.timezone import now_iso
from macro.ahr999 import DEFAULT_CSV, load_turning_points_csv

logger = get_logger("ahr999_import")

META_IMPORTED = "ahr999_csv_imported_v1"


def import_csv_turning_points(
    config_path: Path | None = None,
    *,
    csv_path: Path | str | None = None,
    force: bool = False,
) -> int:
    config = load_config(config_path)
    db = get_db(config)
    with db.connect() as conn:
        if not force and db.get_meta(conn, META_IMPORTED):
            existing = ahr999_repo.count_turning_points(conn)
            if existing > 0:
                logger.info("CSV already imported (%s points)", existing)
                return 0
        df = load_turning_points_csv(csv_path or DEFAULT_CSV)
        inserted = 0
        for _, row in df.iterrows():
            date_str = pd.Timestamp(row["date"]).strftime("%Y-%m-%d")
            if ahr999_repo.turning_point_exists(conn, date_str):
                continue
            point = {
                "date": date_str,
                "date_precision": row.get("date_precision") or "day",
                "point_type": row.get("point_type"),
                "is_extreme": bool(row.get("is_extreme")),
                "ahr999": row.get("ahr999"),
                "btc_price": row.get("btc_price"),
                "btc_price_date": (
                    pd.Timestamp(row["btc_price_date"]).strftime("%Y-%m-%d")
                    if pd.notna(row.get("btc_price_date"))
                    else None
                ),
                "related_btc_price": row.get("related_btc_price"),
                "related_btc_date": (
                    pd.Timestamp(row["related_btc_date"]).strftime("%Y-%m-%d")
                    if pd.notna(row.get("related_btc_date"))
                    else None
                ),
                "ahr999_btc_ratio": row.get("ahr999_btc_ratio"),
                "note": row.get("note") or "",
                "source": ahr999_repo.SOURCE_MANUAL_IMPORT,
            }
            rid = ahr999_repo.insert_turning_point(conn, point)
            if rid:
                inserted += 1
        db.set_meta(conn, META_IMPORTED, now_iso())
    logger.info("Imported %s turning points from CSV", inserted)
    return inserted


def main() -> None:
    parser = argparse.ArgumentParser(description="Import AHR999 turning points CSV into DB")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--csv", type=Path, default=None)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    count = import_csv_turning_points(args.config, csv_path=args.csv, force=args.force)
    print(f"imported={count}")


if __name__ == "__main__":
    main()
