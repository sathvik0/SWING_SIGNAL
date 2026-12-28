"""API smoke tests against a temporary snapshot directory."""

import json

import pytest
from fastapi.testclient import TestClient

from backend.api import app as api


@pytest.fixture
def client(tmp_path, monkeypatch):
    snap = tmp_path / "snapshot"
    (snap / "backtests").mkdir(parents=True)
    (snap / "stock").mkdir()
    (snap / "summary.json").write_text(json.dumps({"as_of": "2026-01-02", "n_signals": 1}))
    (snap / "signals.json").write_text(json.dumps({"date": "2026-01-02", "signals": []}))
    (snap / "backtests" / "darvas_box.json").write_text(json.dumps({"strategy": "darvas_box"}))
    (snap / "stock" / "AAA.json").write_text(json.dumps({"symbol": "AAA"}))
    monkeypatch.setattr(api, "snapshot_path", lambda name: snap / name)
    monkeypatch.setattr(api, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    monkeypatch.setattr(api, "_watchlist_path", lambda: tmp_path / "watchlist.csv")
    monkeypatch.setattr(api.get_config().schedule, "eod_time", "")  # no scheduler in tests
    with TestClient(api.app) as c:
        yield c


def test_read_endpoints(client):
    assert client.get("/api/health").json() == {"ok": True}
    assert client.get("/api/summary").json()["as_of"] == "2026-01-02"
    assert client.get("/api/signals").json()["signals"] == []
    assert client.get("/api/backtests/darvas_box").json()["strategy"] == "darvas_box"
    assert client.get("/api/stocks/aaa").json()["symbol"] == "AAA"
    assert client.get("/api/picks").status_code == 404  # not built
    assert client.get("/api/backtests/..%2Fsecrets").status_code in (400, 404)


def test_coverage_endpoint(client, tmp_path):
    assert client.get("/api/coverage").status_code == 404  # not built yet
    (tmp_path / "snapshot" / "coverage.json").write_text(json.dumps({"gaps_total": 3}))
    assert client.get("/api/coverage").json() == {"gaps_total": 3}


def test_settings_round_trip(client):
    s = client.get("/api/settings").json()
    s["capital"], s["risk_pct"] = 500000, 0.5
    assert client.put("/api/settings", json=s).status_code == 200
    assert client.get("/api/settings").json()["capital"] == 500000
    assert client.put("/api/settings", json={**s, "risk_pct": 50}).status_code == 422


def test_watchlist(client):
    w = client.put("/api/watchlist", json={"symbols": ["tcs", "INFY", "tcs"]}).json()
    assert w["symbols"] == ["INFY", "TCS"]
    assert client.get("/api/watchlist").json()["symbols"] == ["INFY", "TCS"]


def test_backtest_validation(client):
    assert client.post("/api/backtest", json={"strategy": "nope"}).status_code == 404
    r = client.post("/api/backtest", json={"strategy": "darvas_box", "params": {"bad": 1}})
    assert r.status_code == 422
