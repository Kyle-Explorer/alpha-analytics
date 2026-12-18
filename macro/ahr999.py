from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CSV = ROOT / "data" / "ahr999_turning_points.csv"

COLUMN_MAP = {
    "日期": "date",
    "日期精度": "date_precision",
    "类型": "point_type",
    "是否极端": "is_extreme",
    "AHR999": "ahr999",
    "BTC价格": "btc_price",
    "BTC价格日期": "btc_price_date",
    "关联BTC高/低点": "related_btc_price",
    "关联BTC日期": "related_btc_date",
    "AHR999/BTC比": "ahr999_btc_ratio",
    "备注": "note",
}

POINT_TYPE_HIGH = "高点"
POINT_TYPE_LOW = "低点"


def _parse_bool_extreme(value: Any) -> bool:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return False
    text = str(value).strip().lower()
    return text in {"是", "yes", "true", "1", "y"}


def _parse_optional_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, float) and pd.isna(value):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_optional_date(value: Any) -> pd.Timestamp | None:
    if value is None or value == "":
        return None
    if isinstance(value, float) and pd.isna(value):
        return None
    ts = pd.to_datetime(str(value).strip(), errors="coerce")
    if pd.isna(ts):
        return None
    return ts


def normalize_turning_points_df(raw: pd.DataFrame) -> pd.DataFrame:
    """Standardize Chinese CSV columns into typed English field names."""
    df = raw.rename(columns=COLUMN_MAP).copy()
    for col in COLUMN_MAP.values():
        if col not in df.columns:
            df[col] = None

    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df["btc_price_date"] = df["btc_price_date"].apply(_parse_optional_date)
    df["related_btc_date"] = df["related_btc_date"].apply(_parse_optional_date)
    df["is_extreme"] = df["is_extreme"].apply(_parse_bool_extreme)
    df["ahr999"] = df["ahr999"].apply(_parse_optional_float)
    df["btc_price"] = df["btc_price"].apply(_parse_optional_float)
    df["related_btc_price"] = df["related_btc_price"].apply(_parse_optional_float)
    df["ahr999_btc_ratio"] = df["ahr999_btc_ratio"].apply(_parse_optional_float)
    df["note"] = df["note"].fillna("").astype(str)
    df["date_precision"] = df["date_precision"].fillna("day").astype(str)
    df["point_type"] = df["point_type"].fillna("").astype(str)

    df = df.dropna(subset=["date"]).sort_values("date").reset_index(drop=True)
    return df


def load_turning_points_csv(path: Path | str | None = None) -> pd.DataFrame:
    csv_path = Path(path) if path else DEFAULT_CSV
    if not csv_path.exists():
        raise FileNotFoundError(f"AHR999 CSV not found: {csv_path}")
    raw = pd.read_csv(csv_path, encoding="utf-8")
    return normalize_turning_points_df(raw)


def turning_points_from_db_rows(rows: list[dict[str, Any]]) -> pd.DataFrame:
    if not rows:
        return normalize_turning_points_df(pd.DataFrame())
    raw = pd.DataFrame(rows)
    rename = {
        "date": "date",
        "date_precision": "date_precision",
        "point_type": "point_type",
        "is_extreme": "is_extreme",
        "ahr999": "ahr999",
        "btc_price": "btc_price",
        "btc_price_date": "btc_price_date",
        "related_btc_price": "related_btc_price",
        "related_btc_date": "related_btc_date",
        "ahr999_btc_ratio": "ahr999_btc_ratio",
        "note": "note",
    }
    df = raw.rename(columns={k: k for k in rename}).copy()
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df["btc_price_date"] = df["btc_price_date"].apply(_parse_optional_date)
    df["related_btc_date"] = df["related_btc_date"].apply(_parse_optional_date)
    df["is_extreme"] = df["is_extreme"].apply(_parse_bool_extreme)
    for col in ("ahr999", "btc_price", "related_btc_price", "ahr999_btc_ratio"):
        if col in df.columns:
            df[col] = df[col].apply(_parse_optional_float)
    if "note" not in df.columns:
        df["note"] = ""
    df["note"] = df["note"].fillna("").astype(str)
    df = df.dropna(subset=["date"]).sort_values("date").reset_index(drop=True)
    return df


def daily_series_to_df(rows: list[dict[str, Any]]) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    return df.sort_values("date").reset_index(drop=True)


def filter_turning_points(
    df: pd.DataFrame,
    *,
    point_type: str | None = None,
    extreme_only: bool = False,
) -> pd.DataFrame:
    out = df.copy()
    if point_type:
        out = out[out["point_type"] == point_type]
    if extreme_only:
        out = out[out["is_extreme"]]
    return out.reset_index(drop=True)


def summarize_turning_points(df: pd.DataFrame) -> dict[str, Any]:
    if df.empty:
        return {
            "latest_point": None,
            "latest_high": None,
            "latest_low": None,
            "extreme_high_count": 0,
            "extreme_low_count": 0,
            "total_count": 0,
        }
    highs = df[df["point_type"] == POINT_TYPE_HIGH]
    lows = df[df["point_type"] == POINT_TYPE_LOW]
    latest = df.iloc[-1]
    latest_high = highs.iloc[-1] if not highs.empty else None
    latest_low = lows.iloc[-1] if not lows.empty else None
    return {
        "latest_point": latest.to_dict(),
        "latest_high": latest_high.to_dict() if latest_high is not None else None,
        "latest_low": latest_low.to_dict() if latest_low is not None else None,
        "extreme_high_count": int(
            ((df["point_type"] == POINT_TYPE_HIGH) & df["is_extreme"]).sum()
        ),
        "extreme_low_count": int(
            ((df["point_type"] == POINT_TYPE_LOW) & df["is_extreme"]).sum()
        ),
        "total_count": len(df),
    }


def _cell_text(cell: ET.Element, ns: str) -> str:
    data = cell.find(f"{{{ns}}}Data")
    if data is None or data.text is None:
        return ""
    return data.text.strip()


def load_turning_points_xml(path: Path | str) -> pd.DataFrame:
    """Parse Excel SpreadsheetML export (worksheet AHR999拐点)."""
    xml_path = Path(path)
    tree = ET.parse(xml_path)
    root = tree.getroot()
    ns = "urn:schemas-microsoft-com:office:spreadsheet"

    worksheet = None
    for ws in root.findall(f"{{{ns}}}Worksheet"):
        name = ws.attrib.get(f"{{{ns}}}Name", "")
        if name == "AHR999拐点":
            worksheet = ws
            break
    if worksheet is None:
        raise ValueError("Worksheet 'AHR999拐点' not found in XML")

    table = worksheet.find(f"{{{ns}}}Table")
    if table is None:
        raise ValueError("No table in AHR999 worksheet")

    rows = table.findall(f"{{{ns}}}Row")
    if not rows:
        return normalize_turning_points_df(pd.DataFrame())

    header_cells = rows[0].findall(f"{{{ns}}}Cell")
    headers = [_cell_text(c, ns) for c in header_cells]
    records: list[dict[str, str]] = []
    for row in rows[1:]:
        cells = row.findall(f"{{{ns}}}Cell")
        values = [_cell_text(c, ns) for c in cells]
        while len(values) < len(headers):
            values.append("")
        records.append(dict(zip(headers, values)))

    raw = pd.DataFrame(records)
    return normalize_turning_points_df(raw)


def marker_style(row: pd.Series) -> dict[str, Any]:
    is_high = row.get("point_type") == POINT_TYPE_HIGH
    is_extreme = bool(row.get("is_extreme"))
    if is_high:
        color = "#dc2626" if not is_extreme else "#991b1b"
        symbol = "triangle-up"
        size = 14 if is_extreme else 10
    else:
        color = "#16a34a" if not is_extreme else "#15803d"
        symbol = "triangle-down"
        size = 14 if is_extreme else 10
    return {"color": color, "symbol": symbol, "size": size}
