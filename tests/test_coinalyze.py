import json
import time

import httpx
import pytest

from collector import coinalyze as ca, heartbeat
from dashboard.formatting import resolve_funding_values


def market(name):
    return dict(symbol_on_exchange=name + "USDT", symbol=name + "USDT_PERP.A",
                exchange="A", quote_asset="USDT", is_perpetual=True)


def test_file_key_only_in_header_exact_match_and_batch(monkeypatch, tmp_path):
    key = tmp_path / "key"
    key.write_text("test-only-secret\n")
    monkeypatch.setenv("COINALYZE_API_KEY_FILE", str(key))
    calls = []
    now = int(time.time())

    def handle(request):
        assert request.url.host == "api.coinalyze.net"
        assert request.headers["api_key"] == "test-only-secret"
        assert "test-only-secret" not in str(request.url)
        endpoint = request.url.path.split("/")[-1]
        calls.append(endpoint)
        if endpoint == "future-markets":
            return httpx.Response(200, json=[market("BTC"), market("1000PEPE"),
                                             dict(market("BAD"), exchange="Z")])
        names = request.url.params["symbols"].split(",")
        assert names == ["BTCUSDT_PERP.A", "1000PEPEUSDT_PERP.A"]
        if endpoint == "open-interest":
            assert request.url.params["convert_to_usd"] == "true"
        return httpx.Response(200, json=[
            dict(symbol=sym, value=-0.05 if endpoint == "predicted-funding-rate" else 123,
                 update=now * 1000, history=[{"t": now, "r": 3}, {"t": now - 300, "r": 2}])
            for sym in reversed(names)
        ])

    client = httpx.Client
    monkeypatch.setattr(ca.httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(handle), **kw))
    fallback = ca.FuturesFallback()
    for name in ("BTC", "1000PEPE", "PEPE", "BAD"):
        snap = {"has_futures": None}
        fallback.supplement(snap, name, catalog_ok=False, upcoming=["1000PEPE"])
        if name in ("PEPE", "BAD"):
            assert snap == {"has_futures": None}
        else:
            assert snap["has_futures"] == 1 and snap[ca.RATE] == -0.0005
            assert snap[ca.OI] == 123 and snap[ca.RATIO] == 3
            assert ca.POSITION not in snap and "last_funding_rate" not in snap
            assert json.loads(snap["futures_provenance"])["fields"][ca.RATE]["observed"] == now
    fallback.close()
    assert calls == ["future-markets", *ca.ENDPOINTS.values()]


def test_primary_wins_and_rate_limit(monkeypatch):
    fallback = ca.FuturesFallback()
    fallback.supplement({"has_futures": 0}, "A", catalog_ok=True)
    fallback.supplement({"has_futures": 1, ca.RATE: 0, ca.RATIO: 2, ca.OI: 0}, "A", catalog_ok=True)
    assert fallback.markets is None
    calls = []

    def blocked(req):
        calls.append(req.url.path)
        return httpx.Response(429, headers={"Retry-After": "120"})

    fallback.client = httpx.Client(base_url="https://api.coinalyze.net/v1/", transport=httpx.MockTransport(blocked))
    fallback.markets = {"A": "AUSDT_PERP.A"}
    snap = {"has_futures": 1, ca.RATE: 0, ca.POSITION: 4}
    start = time.monotonic()
    fallback.supplement(snap, "A", catalog_ok=True)
    assert calls == ["/v1/open-interest"] and fallback.pause_until >= start + 120
    assert snap == {"has_futures": 1, ca.RATE: 0, ca.POSITION: 4}
    fallback.pause_until = 0
    fallback.calls.extend([start] * 35)
    fallback._get("open-interest", ["A", "B"])
    assert len(calls) == 1 and fallback.limited == 3
    fallback.close()


@pytest.mark.parametrize("value,age", [(1, 301), (1, -60), (-1, 0), ("NaN", 0), (None, 0)])
def test_bad_points(value, age):
    assert ca.FuturesFallback._point(dict(value=value, update=(1000-age)*1000), ca.OI, 1000) is None


def test_no_cross_fill_in_detail():
    actual = resolve_funding_values([{"last_funding_rate": 0.1, "funding_interval_hours": 8}],
                                    {"has_futures": 1, "funding_rate": 0.02})
    assert actual == {"funding_rate": 0.02, "last_funding_rate": None, "funding_interval_hours": None}


def test_monitor_no_redirect_or_secret_log(monkeypatch, capsys):
    calls = []

    class Connection:
        def __init__(self, host, timeout):
            calls.append(host)

        def request(self, method, path):
            raise OSError(path)

        def close(self):
            pass

    monkeypatch.setattr(heartbeat.http.client, "HTTPSConnection", Connection)
    secret = "a" * 36
    for host in ("example.org", "hc-ping.com"):
        monkeypatch.setenv("ALPHA_HC_ANALYSIS_URL", "https://" + host + "/" + secret)
        heartbeat.ping("ANALYSIS")
    assert calls == ["hc-ping.com"]
    assert secret not in capsys.readouterr().out


def test_offline_archive_is_separate_sorted_idempotent():
    import io
    import sqlite3
    import zipfile
    from datetime import date
    from scripts.archive_futures_metrics import import_day

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("data.csv", (
            "create_time,symbol,sum_open_interest_value,count_long_short_ratio,sum_toptrader_long_short_ratio\n"
            "2026-12-20 00:05:00,BTCUSDT,1000,2.3,3.4\n"
            "2026-12-20 00:00:00,BTCUSDT,900,2,3\n"
        ))
    conn = sqlite3.connect(":memory:")
    args = conn, "BTCUSDT", date(2026, 12, 20), buf.getvalue()
    assert import_day(*args) == 2
    assert import_day(*args) == 0
    assert conn.execute("SELECT oi_usd, account_ratio, top_position_ratio FROM daily_metrics "
                        "ORDER BY observed_utc").fetchall() == [(900, 2, 3), (1000, 2.3, 3.4)]
    with pytest.raises(ValueError):
        import_day(conn, "ETHUSDT", *args[2:])
    conn.close()


def test_partial_response_never_overwrites_binance():
    fallback = ca.FuturesFallback()
    fallback.markets = {"A": "AUSDT_PERP.A"}
    now = int(time.time())
    fallback.cache["AUSDT_PERP.A"] = {
        ca.RATE: (-0.02, now, now), ca.OI: (432, now, now), ca.RATIO: (3, now, now)
    }
    snapshot = {"has_futures": 1, ca.RATE: 0, ca.RATIO: 1.8, ca.POSITION: 2.5}
    fallback.supplement(snapshot, "A", catalog_ok=True)
    assert snapshot[ca.RATE] == 0 and snapshot[ca.RATIO] == 1.8 and snapshot[ca.POSITION] == 2.5
    assert snapshot[ca.OI] == 432
    assert list(json.loads(snapshot["futures_provenance"])["fields"]) == [ca.OI]
