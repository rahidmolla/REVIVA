import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("REVIVA_DB_PATH", str(tmp_path / "test.db"))
    import importlib
    import backend.app as module
    module.DB_PATH = Path(tmp_path / "test.db")
    module.store = module.Store(module.DB_PATH)
    module.app.dependency_overrides = {}
    with TestClient(module.app) as c:
        yield c


def test_health_and_deterministic_run(client):
    assert client.get("/health").json()["status"] == "ok"
    response = client.post("/api/runs", json={"name": "test"})
    assert response.status_code == 201
    run = response.json()
    assert run["status"] == "completed"
    assert len(run["orders"]) == 20
    assert run["effect_count"] == 60


def test_order_13_timeout_recovery_and_incident(client):
    run = client.post("/api/runs").json()
    events = client.get(f"/api/runs/{run['id']}/timeline").json()["events"]
    types = [e["event_type"] for e in events if e["order_no"] == 13]
    assert "timeout_ambiguous" in types
    assert "incident_resolved" in types
    incidents = client.get("/api/incidents").json()["incidents"]
    assert incidents[0]["lesson_verified"] == 1


def test_replay_uses_verified_lesson_without_duplicate_effects(client):
    original = client.post("/api/runs").json()
    replay = client.post(f"/api/runs/{original['id']}/replay")
    assert replay.status_code == 201
    replay_run = replay.json()
    assert replay_run["replay_of"] == original["id"]
    assert replay_run["effect_count"] == 60
    events = client.get(f"/api/runs/{replay_run['id']}/timeline").json()["events"]
    assert any(e["event_type"] == "lesson_applied" for e in events)
    assert not any(e["event_type"] == "timeout_ambiguous" for e in events)


def test_verification_evidence_and_exact_operation_counts(client):
    run = client.post("/api/runs").json()
    assert run["verification"]["passed"] is True
    assert run["verification"]["operation_counts"] == {"payment": 20, "inventory": 20, "fulfillment": 20}
    assert run["verification"]["duplicate_effects"] == 0
    assert run["effect_count"] == 60


def test_static_dashboard_is_served_by_same_process(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "REVIVA" in response.text


def test_verification_failure_is_not_reported_as_success(client):
    run = client.post("/api/runs").json()
    module = __import__("backend.app", fromlist=["store"])
    with module.store.connect() as db:
        db.execute("DELETE FROM effects WHERE run_id=? AND operation='fulfillment' AND order_no=13", (run["id"],))
        db.commit()
    result = client.get(f"/api/runs/{run['id']}").json()
    assert result["status"] == "verification_failed"
    assert result["verification"]["passed"] is False


def test_idempotent_effect_request_reuses_existing_effect(client):
    run = client.post("/api/runs").json()
    module = __import__("backend.app", fromlist=["store", "effect"])
    with module.store.connect() as db:
        before = db.execute("SELECT COUNT(*) FROM effects WHERE run_id=?", (run["id"],)).fetchone()[0]
        module.effect(db, run["id"], 13, "fulfillment")
        db.commit()
        after = db.execute("SELECT COUNT(*) FROM effects WHERE run_id=?", (run["id"],)).fetchone()[0]
    assert before == after == 60
