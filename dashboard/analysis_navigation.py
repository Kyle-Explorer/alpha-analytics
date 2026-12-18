from __future__ import annotations

from typing import Any, Mapping
from urllib.parse import quote

ANALYSIS_JUMP_TOKEN_PARAM = "aa_token"
ANALYSIS_JUMP_SYMBOL_PARAM = "s"


def build_analysis_jump_url(token_id: int, symbol: str) -> str:
    safe_symbol = quote(str(symbol), safe="")
    return f"?{ANALYSIS_JUMP_TOKEN_PARAM}={token_id}&{ANALYSIS_JUMP_SYMBOL_PARAM}={safe_symbol}"


def _query_param_value(params: Mapping[str, Any], key: str) -> str | None:
    val = params.get(key)
    if val is None:
        return None
    if isinstance(val, list):
        return str(val[0]).strip() if val else None
    return str(val).strip()


def parse_analysis_jump_params(params: Mapping[str, Any]) -> tuple[int, str] | None:
    token_raw = _query_param_value(params, ANALYSIS_JUMP_TOKEN_PARAM)
    symbol_raw = _query_param_value(params, ANALYSIS_JUMP_SYMBOL_PARAM)
    if not token_raw or not symbol_raw:
        return None
    try:
        token_id = int(token_raw)
    except (TypeError, ValueError):
        return None
    if token_id <= 0:
        return None
    return token_id, symbol_raw
