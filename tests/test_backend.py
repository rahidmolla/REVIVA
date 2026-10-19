import os
import sqlite3
import subprocess
import sys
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
    assert "order-grid" in response.text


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


def test_verified_lesson_survives_store_restart_and_unverified_lesson_is_rejected(client, tmp_path):
    run = client.post("/api/runs").json()
    module = __import__("backend.app", fromlist=["Store"])
    restarted = module.Store(module.DB_PATH)
    with restarted.connect() as db:
        lesson = db.execute("SELECT id, verified FROM lessons WHERE id=?", (run["lesson_id"],)).fetchone()
        assert lesson["verified"] == 1
        db.execute("UPDATE lessons SET verified=0 WHERE id=?", (run["lesson_id"],))
        db.commit()
    response = client.post(f"/api/runs/{run['id']}/replay")
    assert response.status_code == 409


def test_execution_events_are_immutable(client):
    run = client.post("/api/runs").json()
    module = __import__("backend.app", fromlist=["store"])
    with pytest.raises(sqlite3.IntegrityError):
        with module.store.connect() as db:
            db.execute("UPDATE events SET message='tampered' WHERE run_id=? AND sequence=1", (run["id"],))


def test_invalid_run_transition_is_rejected(client):
    run = client.post("/api/runs").json()
    module = __import__("backend.app", fromlist=["store", "transition"])
    with module.store.connect() as db:
        with pytest.raises(ValueError, match="invalid run transition"):
            module.transition(db, run["id"], "running")


def test_incompatible_request_cannot_reuse_idempotency_key(client):
    run = client.post("/api/runs").json()
    module = __import__("backend.app", fromlist=["store", "effect"])
    with module.store.connect() as db:
        with pytest.raises(ValueError, match="incompatible request"):
            module.effect(db, run["id"], 13, "fulfillment", request_fingerprint="different-business-request")


def test_timeout_before_effect_retries_then_commits_once(client):
    run = client.post("/api/runs", json={"failure_mode": "timeout_before_effect", "ambiguous_outcomes": 1}).json()
    assert run["status"] == "completed"
    assert run["effect_count"] == 60
    assert run["verification"]["duplicate_effects"] == 0
    events = client.get(f"/api/runs/{run['id']}/timeline").json()["events"]
    order_13 = [event for event in events if event["order_no"] == 13 and event["operation"] == "fulfillment"]
    assert sum(event["event_type"] == "timeout_ambiguous" for event in order_13) == 2
    assert any(event["event_type"] == "effect_committed" for event in order_13)


def test_repeated_ambiguity_exhausts_retry_limit_and_needs_review(client):
    run = client.post("/api/runs", json={"failure_mode": "repeated_ambiguous_outcomes"}).json()
    assert run["status"] == "needs_review"
    assert run["verification"]["passed"] is False
    assert run["verification"]["duplicate_effects"] == 0
    assert run["effect_count"] == 38
    events = client.get(f"/api/runs/{run['id']}/timeline").json()["events"]
    assert any(event["event_type"] == "needs_review" for event in events)
    recovery_ambiguities = [event for event in events if event["event_type"] == "timeout_ambiguous" and event["data"].get("retry_count")]
    assert len(recovery_ambiguities) == 3


def test_explicit_unresolved_state_never_reports_success(client):
    run = client.post("/api/runs", json={"failure_mode": "unresolved"}).json()
    assert run["status"] == "needs_review"
    assert run["verification"]["passed"] is False
    recovery_check = next(check for check in run["verification"]["checks"] if check["key"] == "recovery")
    assert recovery_check["passed"] is False


def test_replay_discovers_matching_lesson_not_source_run_pointer(client):
    first = client.post("/api/runs").json()
    second = client.post("/api/runs").json()
    module = __import__("backend.app", fromlist=["store"])
    with module.store.connect() as db:
        db.execute("UPDATE runs SET lesson_id=NULL WHERE id=?", (second["id"],))
        db.commit()
    replay = client.post(f"/api/runs/{second['id']}/replay")
    assert replay.status_code == 201
    result = replay.json()
    assert result["matched_lesson_id"] in {first["lesson_id"], second["lesson_id"]}
    assert result["lesson_match"] is True
    events = client.get(f"/api/runs/{result['id']}/timeline").json()["events"]
    assert any(event["event_type"] == "lesson_match" for event in events)


def test_matching_lesson_survives_a_fresh_application_process(client, tmp_path):
    source = client.post("/api/runs").json()
    module = __import__("backend.app", fromlist=["DB_PATH"])
    script = (
        "from fastapi.testclient import TestClient; "
        "from backend.app import app; "
        f"c=TestClient(app); r=c.post('/api/runs/{source['id']}/replay'); "
        "print(r.status_code, r.json().get('lesson_match'), r.json().get('matched_lesson_id'))"
    )
    env = os.environ.copy()
    env["REVIVA_DB_PATH"] = str(module.DB_PATH)
    completed = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, check=True)
    assert completed.stdout.strip().split()[0:2] == ["201", "True"]


def test_incompatible_persisted_lesson_is_not_reused(client):
    source = client.post("/api/runs").json()
    module = __import__("backend.app", fromlist=["store"])
    with module.store.connect() as db:
        db.execute("UPDATE lessons SET failure_class='different_failure', scenario_signature='incompatible' WHERE id=?", (source["lesson_id"],))
        db.commit()
    response = client.post(f"/api/runs/{source['id']}/replay")
    assert response.status_code == 409


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("workflow_type", "other_workflow"),
        ("failure_class", "other_failure"),
        ("operation", "payment"),
        ("scenario_signature", "wrong_signature"),
    ],
)
def test_each_lesson_match_dimension_is_required(client, field, value):
    source = client.post("/api/runs").json()
    module = __import__("backend.app", fromlist=["store"])
    with module.store.connect() as db:
        db.execute(f"UPDATE lessons SET {field}=? WHERE id=?", (value, source["lesson_id"]))
        db.commit()
    assert client.post(f"/api/runs/{source['id']}/replay").status_code == 409
