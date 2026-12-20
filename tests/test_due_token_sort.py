from __future__ import annotations

from collector.tier_manager import select_tokens_for_collection


class _Token:
    def __init__(self, **kwargs):
        self._data = kwargs

    def __getitem__(self, key):
        return self._data[key]

    def keys(self):
        return self._data.keys()


class _Db:
    def get_collectible_tokens(self, conn):
        return [
            _Token(id=1, symbol="ZZZ", tier=1, last_collected_at="2026-12-20T12:00:00+08:00"),
            _Token(id=2, symbol="AAA", tier=1, last_collected_at=None),
            _Token(id=3, symbol="MMM", tier=1, last_collected_at="2026-12-20T08:00:00+08:00"),
        ]


def test_due_tokens_never_collected_first(monkeypatch):
    from collector import tier_manager as tm

    monkeypatch.setattr(tm, "is_due_for_collection", lambda *_a, **_k: True)
    due, stats = select_tokens_for_collection(None, _Db(), {}, bootstrap=False)
    assert [t["symbol"] for t in due] == ["AAA", "MMM", "ZZZ"]
    assert stats["due"] == 3


def test_serverless_due_alpha_before_spot_only(monkeypatch):
    from collector import tier_manager as tm

    class _MixedDb:
        def get_collectible_tokens(self, conn):
            return [
                _Token(
                    id=1,
                    symbol="SPOT",
                    tier=1,
                    last_collected_at=None,
                    is_spot_only=1,
                ),
                _Token(
                    id=2,
                    symbol="ALPHA",
                    tier=1,
                    last_collected_at=None,
                    is_spot_only=0,
                ),
            ]

    monkeypatch.setattr(tm, "is_due_for_collection", lambda *_a, **_k: True)
    due, _stats = select_tokens_for_collection(
        None, _MixedDb(), {"runtime": {"serverless": True}}, bootstrap=False
    )
    assert [t["symbol"] for t in due] == ["ALPHA", "SPOT"]