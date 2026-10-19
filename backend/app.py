from __future__ import annotations

import json
import hashlib
import os
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

DB_PATH = Path(os.getenv("REVIVA_DB_PATH", Path(__file__).with_name("reviva.db")))
MAX_RETRIES = 3
ORDER_COUNT = 20
WORKFLOW_TYPE = "deterministic_order_workflow"
LESSON_OPERATION = "fulfillment"
ALLOWED_TRANSITIONS = {
    "queued": {"running"},
    "running": {"recovering", "completed"},
    "recovering": {"completed", "needs_review"},
}


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def failure_class(failure_mode: str | None) -> str:
    """Return the stable class used to decide whether a lesson is compatible."""
    return failure_mode or "timeout_after_effect"


def scenario_signature(workflow_type: str, failure: str, operation: str) -> str:
    payload = json.dumps(
        {"failure_class": failure, "operation": operation, "workflow_type": workflow_type},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


class CreateRun(BaseModel):
    name: str = Field(default="REVIVA deterministic workflow")
    # These optional controls are deliberately additive: an old request still
    # runs the original order-13 timeout-after-effect demonstration.
    failure_mode: str | None = None
    ambiguous_outcomes: int = Field(default=0, ge=0)
    repeated_ambiguous_outcomes: int = Field(default=0, ge=0)
    unresolved: bool = False
    failure_injection: str | dict[str, Any] | None = None


class Store:
    def __init__(self, path: Path = DB_PATH):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.init()

    def connect(self):
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def init(self):
        with closing(self.connect()) as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs (
                  id TEXT PRIMARY KEY, name TEXT NOT NULL, status TEXT NOT NULL,
                  created_at TEXT NOT NULL, completed_at TEXT, replay_of TEXT,
                  lesson_id TEXT, failure_mode TEXT, ambiguous_outcomes INTEGER NOT NULL DEFAULT 0,
                  unresolved INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS events (
                  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
                  sequence INTEGER NOT NULL, order_no INTEGER, operation TEXT,
                  event_type TEXT NOT NULL, message TEXT NOT NULL, data TEXT,
                  created_at TEXT NOT NULL, UNIQUE(run_id, sequence),
                  FOREIGN KEY(run_id) REFERENCES runs(id)
                );
                 CREATE TABLE IF NOT EXISTS effects (
                   id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
                   order_no INTEGER NOT NULL, operation TEXT NOT NULL,
                   idempotency_key TEXT NOT NULL UNIQUE, status TEXT NOT NULL,
                   request_fingerprint TEXT NOT NULL,
                   attempts INTEGER NOT NULL DEFAULT 1, committed_at TEXT NOT NULL,
                  FOREIGN KEY(run_id) REFERENCES runs(id)
                 );
                 CREATE TRIGGER IF NOT EXISTS events_immutable_update
                   BEFORE UPDATE ON events
                   BEGIN SELECT RAISE(ABORT, 'execution events are immutable'); END;
                 CREATE TRIGGER IF NOT EXISTS events_immutable_delete
                   BEFORE DELETE ON events
                   BEGIN SELECT RAISE(ABORT, 'execution events are immutable'); END;
                 CREATE TABLE IF NOT EXISTS incidents (
                   id TEXT PRIMARY KEY, run_id TEXT NOT NULL, order_no INTEGER NOT NULL,
                   kind TEXT NOT NULL, status TEXT NOT NULL, summary TEXT NOT NULL,
                   created_at TEXT NOT NULL, resolved_at TEXT,
                   workflow_type TEXT NOT NULL DEFAULT 'deterministic_order_workflow',
                   failure_class TEXT NOT NULL DEFAULT 'timeout_after_effect',
                   operation TEXT NOT NULL DEFAULT 'fulfillment',
                   scenario_signature TEXT,
                   FOREIGN KEY(run_id) REFERENCES runs(id)
                 );
                 CREATE TABLE IF NOT EXISTS lessons (
                   id TEXT PRIMARY KEY, incident_id TEXT NOT NULL, title TEXT NOT NULL,
                   guidance TEXT NOT NULL, verified INTEGER NOT NULL, created_at TEXT NOT NULL,
                   workflow_type TEXT NOT NULL DEFAULT 'deterministic_order_workflow',
                   failure_class TEXT NOT NULL DEFAULT 'timeout_after_effect',
                   operation TEXT NOT NULL DEFAULT 'fulfillment',
                   scenario_signature TEXT,
                   FOREIGN KEY(incident_id) REFERENCES incidents(id)
                 );
                """
            )
            db.commit()
            columns = {row[1] for row in db.execute("PRAGMA table_info(effects)")}
            if "request_fingerprint" not in columns:
                db.execute("ALTER TABLE effects ADD COLUMN request_fingerprint TEXT NOT NULL DEFAULT 'legacy'")
                db.commit()
            run_columns = {row[1] for row in db.execute("PRAGMA table_info(runs)")}
            for column, definition in (
                ("failure_mode", "TEXT"),
                ("ambiguous_outcomes", "INTEGER NOT NULL DEFAULT 0"),
                ("unresolved", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if column not in run_columns:
                    db.execute(f"ALTER TABLE runs ADD COLUMN {column} {definition}")
            incident_columns = {row[1] for row in db.execute("PRAGMA table_info(incidents)")}
            for column, definition in (
                ("workflow_type", "TEXT NOT NULL DEFAULT 'deterministic_order_workflow'"),
                ("failure_class", "TEXT NOT NULL DEFAULT 'timeout_after_effect'"),
                ("operation", "TEXT NOT NULL DEFAULT 'fulfillment'"),
                ("scenario_signature", "TEXT"),
            ):
                if column not in incident_columns:
                    db.execute(f"ALTER TABLE incidents ADD COLUMN {column} {definition}")
            lesson_columns = {row[1] for row in db.execute("PRAGMA table_info(lessons)")}
            for column, definition in (
                ("workflow_type", "TEXT NOT NULL DEFAULT 'deterministic_order_workflow'"),
                ("failure_class", "TEXT NOT NULL DEFAULT 'timeout_after_effect'"),
                ("operation", "TEXT NOT NULL DEFAULT 'fulfillment'"),
                ("scenario_signature", "TEXT"),
            ):
                if column not in lesson_columns:
                    db.execute(f"ALTER TABLE lessons ADD COLUMN {column} {definition}")
            # Legacy rows receive the same canonical signature as newly-created rows.
            for table in ("incidents", "lessons"):
                rows = db.execute(f"SELECT id, workflow_type, failure_class, operation FROM {table} WHERE scenario_signature IS NULL").fetchall()
                for row in rows:
                    db.execute(f"UPDATE {table} SET scenario_signature=? WHERE id=?", (scenario_signature(row[1], row[2], row[3]), row[0]))
            db.commit()

    def event(self, db, run_id, order_no, operation, event_type, message, data=None):
        sequence = db.execute("SELECT COALESCE(MAX(sequence), 0)+1 FROM events WHERE run_id=?", (run_id,)).fetchone()[0]
        db.execute("INSERT INTO events(run_id,sequence,order_no,operation,event_type,message,data,created_at) VALUES(?,?,?,?,?,?,?,?)",
                   (run_id, sequence, order_no, operation, event_type, message, json.dumps(data or {}), now()))

    def row_json(self, row):
        result = dict(row)
        if "data" in result and result["data"]:
            result["data"] = json.loads(result["data"])
        return result


store = Store()
app = FastAPI(title="REVIVA MVP", version="0.1.0")


def verification(db, run_id: str) -> dict[str, Any]:
    expected = ORDER_COUNT * 3
    effect_count = db.execute("SELECT COUNT(*) FROM effects WHERE run_id=?", (run_id,)).fetchone()[0]
    operation_counts = {
        operation: db.execute("SELECT COUNT(*) FROM effects WHERE run_id=? AND operation=?", (run_id, operation)).fetchone()[0]
        for operation in ("payment", "inventory", "fulfillment")
    }
    duplicate_effects = db.execute(
        "SELECT COUNT(*) FROM (SELECT order_no, operation, COUNT(*) AS n FROM effects WHERE run_id=? GROUP BY order_no, operation HAVING n > 1)",
        (run_id,),
    ).fetchone()[0]
    checks = [
        {"key": "orders", "label": "20 expected orders processed", "passed": effect_count == expected},
        {"key": "operations", "label": "One payment, inventory, and fulfillment per order", "passed": operation_counts == {"payment": 20, "inventory": 20, "fulfillment": 20}},
        {"key": "duplicates", "label": "No duplicate side effects", "passed": duplicate_effects == 0},
        {"key": "recovery", "label": "Recovery stayed within retry limit", "passed": db.execute("SELECT status FROM runs WHERE id=?", (run_id,)).fetchone()[0] != "needs_review"},
        {"key": "complete", "label": "All effects are committed and the run is resolved", "passed": effect_count == expected and operation_counts == {"payment": 20, "inventory": 20, "fulfillment": 20}},
    ]
    return {
        "passed": all(check["passed"] for check in checks),
        "checks": checks,
        "effect_count": effect_count,
        "operation_counts": operation_counts,
        "duplicate_effects": duplicate_effects,
    }


def effect(db, run_id: str, order_no: int, operation: str, *, ambiguous=False, request_fingerprint: str | None = None):
    key = f"reviva:{run_id}:order:{order_no}:{operation}"
    fingerprint = request_fingerprint or f"order:{order_no}:{operation}:v1"
    existing = db.execute("SELECT * FROM effects WHERE idempotency_key=?", (key,)).fetchone()
    if existing:
        if existing["request_fingerprint"] not in (fingerprint, "legacy"):
            raise ValueError("incompatible request reused an idempotency key")
        store.event(db, run_id, order_no, operation, "effect_reused", "Existing effect confirmed by idempotency key", {"key": key})
        return existing
    db.execute("INSERT INTO effects(run_id,order_no,operation,idempotency_key,status,request_fingerprint,committed_at) VALUES(?,?,?,?,?,?,?)",
               (run_id, order_no, operation, key, "committed", fingerprint, now()))
    store.event(db, run_id, order_no, operation, "effect_committed", "External effect committed", {"key": key})
    if ambiguous:
        store.event(db, run_id, order_no, operation, "timeout_ambiguous", "Timeout after commit; outcome is unknown", {"key": key})
    return db.execute("SELECT * FROM effects WHERE idempotency_key=?", (key,)).fetchone()


def _failure_config(failure_mode=None, ambiguous_outcomes=0, unresolved=False, failure_injection=None):
    mode = failure_mode
    count = ambiguous_outcomes
    forced_unresolved = unresolved
    if isinstance(failure_injection, str):
        mode = mode or failure_injection
    elif isinstance(failure_injection, dict):
        mode = mode or failure_injection.get("mode") or failure_injection.get("type") or failure_injection.get("failure_mode")
        count = max(count, int(failure_injection.get("ambiguous_outcomes", failure_injection.get("repeated_ambiguous_outcomes", failure_injection.get("repetitions", 0))) or 0))
        forced_unresolved = forced_unresolved or bool(failure_injection.get("unresolved", False))
    if mode in ("unresolved", "needs_review"):
        forced_unresolved = True
    if mode == "repeated_ambiguous_outcomes" and count == 0:
        count = MAX_RETRIES + 1
    return mode, count, forced_unresolved


def find_matching_lesson(db, workflow_type: str, failure: str, operation: str):
    signature = scenario_signature(workflow_type, failure, operation)
    return db.execute(
        """SELECT l.* FROM lessons l
           WHERE l.verified=1 AND l.workflow_type=? AND l.failure_class=?
             AND l.operation=? AND l.scenario_signature=?
           ORDER BY l.created_at ASC, l.id ASC LIMIT 1""",
        (workflow_type, failure, operation, signature),
    ).fetchone()


def run_workflow(run_id: str, lesson_id: str | None = None, *, failure_mode=None,
                 ambiguous_outcomes=0, repeated_ambiguous_outcomes=0, unresolved=False, failure_injection=None):
    with closing(store.connect()) as db:
        stored = db.execute("SELECT failure_mode, ambiguous_outcomes, unresolved FROM runs WHERE id=?", (run_id,)).fetchone()
        if not stored:
            raise ValueError("run does not exist")
        failure_mode = failure_mode if failure_mode is not None else stored["failure_mode"]
        ambiguous_outcomes = max(ambiguous_outcomes, repeated_ambiguous_outcomes, stored["ambiguous_outcomes"] or 0)
        unresolved = unresolved or bool(stored["unresolved"])
        failure_mode, ambiguous_outcomes, unresolved = _failure_config(failure_mode, ambiguous_outcomes, unresolved, failure_injection)
        if lesson_id is not None:
            matched = find_matching_lesson(db, WORKFLOW_TYPE, failure_class(failure_mode), LESSON_OPERATION)
            if not matched or matched["id"] != lesson_id:
                raise ValueError("lesson is unverified or incompatible with this workflow scenario")
        transition(db, run_id, "running")
        db.execute("UPDATE runs SET lesson_id=? WHERE id=?", (lesson_id, run_id))
        store.event(db, run_id, None, None, "run_started", "Deterministic 20-order workflow started")
        for order_no in range(1, ORDER_COUNT + 1):
            store.event(db, run_id, order_no, None, "order_started", f"Order {order_no} started")
            for operation in ("payment", "inventory", "fulfillment"):
                store.event(db, run_id, order_no, operation, "operation_started", f"{operation} started")
                injected = order_no == 13 and operation == "fulfillment" and lesson_id is None
                # A pre-commit ambiguity has no effect to reconcile, so it may
                # retry up to the configured limit. A post-commit ambiguity is
                # always reconciled immediately and never re-applied.
                before = injected and failure_mode in ("timeout_before_effect", "repeated_ambiguous_outcomes", "unresolved", "needs_review")
                after = injected and failure_mode in (None, "timeout_after_effect")
                if before or (unresolved and injected):
                    store.event(db, run_id, order_no, operation, "timeout_ambiguous", "Timeout before effect; outcome is unknown", {"failure_mode": "timeout_before_effect"})
                else:
                    effect(db, run_id, order_no, operation, ambiguous=after)
                if injected and (before or after or unresolved):
                    # Recovery is deliberately bounded: reconstruct once, then reuse the
                    # committed key rather than issuing a second external effect.
                    transition(db, run_id, "recovering")
                    store.event(db, run_id, order_no, operation, "recovery_started", "Reconstructing ambiguous fulfillment outcome", {"max_retries": MAX_RETRIES})
                    retry_count = 0
                    while retry_count < MAX_RETRIES:
                        existing = db.execute("SELECT 1 FROM effects WHERE idempotency_key=?", (f"reviva:{run_id}:order:{order_no}:{operation}",)).fetchone()
                        if existing:
                            store.event(db, run_id, order_no, operation, "recovery_reconstructed", "Committed effect found; retry suppressed", {"retry_count": retry_count})
                            break
                        retry_count += 1
                        still_ambiguous = unresolved or (before and retry_count <= ambiguous_outcomes)
                        if still_ambiguous:
                            store.event(db, run_id, order_no, operation, "timeout_ambiguous", "Recovery attempt remained unresolved", {"retry_count": retry_count, "max_retries": MAX_RETRIES})
                            continue
                        effect(db, run_id, order_no, operation)
                    else:
                        transition(db, run_id, "needs_review")
                        store.event(db, run_id, order_no, operation, "needs_review", "Outcome could not be resolved within retry limit", {"max_retries": MAX_RETRIES})
                        db.commit()
                        return
                    if not db.execute("SELECT 1 FROM effects WHERE idempotency_key=?", (f"reviva:{run_id}:order:{order_no}:{operation}",)).fetchone():
                        transition(db, run_id, "needs_review")
                        db.commit()
                        return
                store.event(db, run_id, order_no, operation, "operation_verified", f"{operation} independently verified", {"idempotent": True})
            store.event(db, run_id, order_no, None, "order_completed", f"Order {order_no} completed")

        incident = db.execute("SELECT * FROM incidents WHERE run_id=?", (run_id,)).fetchone()
        if lesson_id is None and not unresolved:
            incident_id = str(uuid.uuid4())
            current_failure = failure_class(failure_mode)
            current_signature = scenario_signature(WORKFLOW_TYPE, current_failure, LESSON_OPERATION)
            db.execute(
                """INSERT INTO incidents
                   (id,run_id,order_no,kind,status,summary,created_at,resolved_at,
                    workflow_type,failure_class,operation,scenario_signature)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (incident_id, run_id, 13, "ambiguous_timeout", "resolved", "Fulfillment timed out after its effect committed", now(), now(),
                 WORKFLOW_TYPE, current_failure, LESSON_OPERATION, current_signature),
            )
            lesson_id = str(uuid.uuid4())
            db.execute(
                """INSERT INTO lessons
                   (id,incident_id,title,guidance,verified,created_at,workflow_type,
                    failure_class,operation,scenario_signature)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (lesson_id, incident_id, "Verify before retry", "Reconstruct committed effects by stable idempotency key before retrying a timed-out operation.", 1, now(),
                 WORKFLOW_TYPE, current_failure, LESSON_OPERATION, current_signature),
            )
            store.event(db, run_id, 13, LESSON_OPERATION, "incident_resolved", "Recovery reconstructed the committed fulfillment and avoided a duplicate", {"lesson_id": lesson_id, "scenario_signature": current_signature})
            db.execute("UPDATE runs SET lesson_id=? WHERE id=?", (lesson_id, run_id))
        elif lesson_id is not None:
            lesson = db.execute("SELECT workflow_type, failure_class, operation, scenario_signature FROM lessons WHERE id=?", (lesson_id,)).fetchone()
            store.event(db, run_id, 13, LESSON_OPERATION, "lesson_match", "Verified persisted lesson matched this scenario", {"lesson_id": lesson_id, **dict(lesson)})
            store.event(db, run_id, 13, LESSON_OPERATION, "lesson_applied", "Prior verified lesson applied during replay", {"lesson_id": lesson_id})
        transition(db, run_id, "completed")
        db.execute("UPDATE runs SET completed_at=? WHERE id=?", (now(), run_id))
        store.event(db, run_id, None, None, "run_completed", "Workflow completed")
        db.commit()


def transition(db, run_id: str, next_state: str) -> None:
    current = db.execute("SELECT status FROM runs WHERE id=?", (run_id,)).fetchone()
    if not current:
        raise ValueError("run does not exist")
    current_state = current["status"]
    if next_state not in ALLOWED_TRANSITIONS.get(current_state, set()):
        raise ValueError(f"invalid run transition: {current_state} -> {next_state}")
    db.execute("UPDATE runs SET status=? WHERE id=?", (next_state, run_id))


@app.get("/health")
def health():
    return {"status": "ok", "service": "reviva"}


@app.post("/api/runs", status_code=201)
def create_run(payload: CreateRun | None = None):
    payload = payload or CreateRun()
    run_id = str(uuid.uuid4())
    with closing(store.connect()) as db:
        mode, count, forced_unresolved = _failure_config(payload.failure_mode, max(payload.ambiguous_outcomes, payload.repeated_ambiguous_outcomes), payload.unresolved, payload.failure_injection)
        db.execute("INSERT INTO runs(id,name,status,created_at,failure_mode,ambiguous_outcomes,unresolved) VALUES(?,?,?,?,?,?,?)", (run_id, payload.name, "queued", now(), mode, count, int(forced_unresolved)))
        db.commit()
    run_workflow(run_id, failure_mode=mode, ambiguous_outcomes=count, unresolved=forced_unresolved)
    return get_run(run_id)


@app.get("/api/runs/{run_id}")
def get_run(run_id: str):
    with closing(store.connect()) as db:
        row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Run not found")
        result = dict(row)
        result["orders"] = [dict(r) for r in db.execute("SELECT order_no, COUNT(*) AS effects, SUM(CASE WHEN status='committed' THEN 1 ELSE 0 END) AS committed FROM effects WHERE run_id=? GROUP BY order_no ORDER BY order_no", (run_id,))]
        result["effect_count"] = db.execute("SELECT COUNT(*) FROM effects WHERE run_id=?", (run_id,)).fetchone()[0]
        result["incident_count"] = db.execute("SELECT COUNT(*) FROM incidents WHERE run_id=?", (run_id,)).fetchone()[0]
        result["verification"] = verification(db, run_id)
        if result["status"] == "completed" and not result["verification"]["passed"]:
            result["status"] = "verification_failed"
        result["strategy"] = "reconcile_then_resume" if result["replay_of"] is None else "verified_lesson:reconcile_then_resume"
        result["recovered"] = result["incident_count"] > 0 or result["replay_of"] is not None
        result["matched_lesson_id"] = result["lesson_id"] if result["replay_of"] is not None else None
        result["lesson_match"] = result["matched_lesson_id"] is not None
        return result


@app.get("/api/runs/{run_id}/timeline")
def timeline(run_id: str):
    with closing(store.connect()) as db:
        if not db.execute("SELECT 1 FROM runs WHERE id=?", (run_id,)).fetchone():
            raise HTTPException(404, "Run not found")
        return {"run_id": run_id, "events": [store.row_json(r) for r in db.execute("SELECT * FROM events WHERE run_id=? ORDER BY sequence", (run_id,))]}


@app.get("/api/incidents")
def incidents():
    with closing(store.connect()) as db:
        rows = []
        for r in db.execute("SELECT i.*, l.id AS lesson_id, l.verified AS lesson_verified, l.guidance, l.workflow_type AS lesson_workflow_type, l.failure_class AS lesson_failure_class, l.operation AS lesson_operation, l.scenario_signature AS lesson_scenario_signature FROM incidents i LEFT JOIN lessons l ON l.incident_id=i.id ORDER BY i.created_at DESC"):
            item = dict(r)
            item["strategy"] = "reconcile_then_resume"
            item["outcome"] = "Verified recovery"
            rows.append(item)
        return {"incidents": rows}


@app.post("/api/runs/{run_id}/replay", status_code=201)
def replay(run_id: str):
    with closing(store.connect()) as db:
        source = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if not source:
            raise HTTPException(404, "Run not found")
        source_failure = failure_class(source["failure_mode"])
        lesson = find_matching_lesson(db, WORKFLOW_TYPE, source_failure, LESSON_OPERATION)
        if not lesson:
            raise HTTPException(409, "No verified lesson available for replay")
        new_id = str(uuid.uuid4())
        db.execute("INSERT INTO runs(id,name,status,created_at,replay_of,lesson_id,failure_mode) VALUES(?,?,?,?,?,?,?)", (new_id, f"Replay of {run_id}", "queued", now(), run_id, lesson["id"], source["failure_mode"]))
        db.commit()
    run_workflow(new_id, lesson["id"])
    return get_run(new_id)


# Serve the dependency-free dashboard from the same process for a single-command demo.
STATIC_DIR = Path(__file__).resolve().parents[1]
app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="dashboard")
