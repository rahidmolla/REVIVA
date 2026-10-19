# REVIVA

## Autonomous Workflow Recovery & Continuous Learning Engine

> **Every failure teaches. Every recovery proves. Every lesson makes the next run stronger.**

REVIVA is a deterministic, local-first recovery engine for multi-step workflows that fail after partial progress. The buildathon MVP demonstrates a synthetic order workflow with an ambiguous fulfillment timeout on order 13, state reconstruction, idempotent recovery, independent verification, and persistent verified incident memory.

The project is intentionally safe to run: it uses synthetic orders, SQLite, and simulated business effects. It does not connect to payment providers, customer systems, or external AI services.

## Contents

- [Why REVIVA](#why-reviva)
- [What is implemented](#what-is-implemented)
- [Architecture](#architecture)
- [End-to-end recovery](#end-to-end-recovery)
- [Stack and structure](#stack-and-structure)
- [Run locally](#run-locally)
- [API](#api)
- [Two-minute demo](#two-minute-demo)
- [Testing](#testing)
- [Safety model](#safety-model)
- [Screenshots and media](#screenshots-and-media)
- [Limitations and roadmap](#limitations-and-roadmap)
- [Contributing](#contributing)
- [License and acknowledgments](#license-and-acknowledgments)

## Why REVIVA

Automated workflows often cross multiple systems. A client timeout does not prove that the downstream operation failed: the side effect may already have committed. Blind retries can therefore charge twice, reserve inventory twice, or create duplicate fulfillment.

REVIVA separates **what the workflow observed** from **what the simulated business state contains**. It reconstructs state before retrying, uses stable idempotency keys, bounds unresolved recovery, verifies actual final state, and only then stores a reusable lesson.

## What is implemented

- 20 synthetic orders with payment, inventory, and fulfillment operations.
- Stable per-run, per-order, per-operation idempotency keys.
- Deterministic timeout-after-commit demonstration at order 13.
- Deterministic failure injection for pre-commit ambiguity, repeated ambiguity, and unresolved state.
- Recovery states with bounded retries and `needs_review` escalation.
- SQLite persistence for runs, immutable execution events, effects, incidents, and lessons.
- Verified lesson matching by workflow type, failure class, operation, and SHA-256 scenario signature.
- Replay that discovers a compatible persisted lesson, including after an application restart.
- Independent verification of operation counts, completion, duplicates, and recovery status.
- Responsive dark dashboard with timeline, verification evidence, incident memory, replay, and order-by-order execution state.

## Architecture

```mermaid
flowchart LR
    UI[Dashboard\nHTML / CSS / JavaScript] --> API[FastAPI API]
    API --> CORE[Deterministic Recovery Engine]
    CORE --> TRACE[Execution Events]
    CORE --> ROOT[State Reconstruction]
    CORE --> FLOW[Safe Recovery State Machine]
    CORE --> MEMO[Verified Lesson Matching]
    CORE --> PROOF[Independent Verification]
    TRACE --> DB[(SQLite)]
    ROOT --> DB
    MEMO --> DB
    PROOF --> DB
    DB --> UI
```

## End-to-end recovery

```mermaid
sequenceDiagram
    participant R as Runner
    participant O as Simulated Operations
    participant S as SQLite State
    participant M as MemoCore
    participant P as ProofCore

    R->>O: Process orders 1–12
    O->>S: Commit effects with stable keys
    R->>O: Start order 13 fulfillment
    O->>S: Commit fulfillment effect
    O-->>R: Ambiguous timeout
    R->>S: Reconstruct actual effect state
    S-->>R: Existing idempotency key found
    R->>R: Suppress duplicate retry and resume
    R->>P: Verify 20 orders / 60 effects / zero duplicates
    P-->>M: Store lesson only after verification passes
    R->>M: Replay a separate run
    M-->>R: Match verified lesson by stable signature
```

## Stack and structure

- **Backend:** Python, FastAPI, SQLite
- **Dashboard:** dependency-free HTML, CSS, and browser JavaScript
- **Tests:** pytest and FastAPI `TestClient`
- **Packaging:** Dockerfile and pinned Python lockfile

```text
.
├── backend/
│   ├── app.py                 # FastAPI app, engine, persistence, verification
│   ├── requirements.txt       # Compatible dependency ranges
│   ├── requirements.lock      # Reproducible pinned versions
│   └── .env.example           # Safe local configuration example
├── tests/test_backend.py      # API, recovery, persistence, and safety tests
├── index.html                 # Dashboard markup
├── styles.css                 # Dashboard styling
├── app.js                     # Live API integration and rendering
├── Dockerfile
├── README.md
└── .gitignore
```

## Run locally

Prerequisite: Python 3.10+ and a shell with the repository as the current directory.

```bash
python -m pip install -r backend/requirements.txt
python -m uvicorn backend.app:app --reload
```

Open <http://127.0.0.1:8000>. FastAPI serves the dashboard and API from one process. The default SQLite file is `backend/reviva.db`; it is local runtime state and is ignored by Git.

### Environment

Copy the safe example if you want to use a custom database location:

```bash
copy backend\.env.example backend\.env
```

Then set `REVIVA_DB_PATH` in the process environment. The application reads this variable directly; it does not load `.env` files automatically.

## API

### Health

```http
GET /health
```

Response:

```json
{"status":"ok","service":"reviva"}
```

### Start a run

```http
POST /api/runs
Content-Type: application/json

{"name":"buildathon demo"}
```

The response contains the completed run, its 20 order summaries, verification evidence, and effect count. The default run injects the order 13 timeout-after-commit scenario.

### Inspect a run and timeline

```http
GET /api/runs/{run_id}
GET /api/runs/{run_id}/timeline
```

The run response exposes `effect_count`, `orders`, `verification`, `duplicate_effects`, `lesson_match`, and status. The timeline contains immutable ordered events such as `timeout_ambiguous`, `recovery_reconstructed`, `incident_resolved`, and `lesson_applied`.

### Incident memory

```http
GET /api/incidents
```

Returns persisted incidents with lesson verification and matching metadata.

### Replay learned memory

```http
POST /api/runs/{run_id}/replay
```

Replay searches SQLite for a verified lesson compatible with workflow type, failure class, operation, and scenario signature. It returns HTTP 409 when no compatible verified lesson exists.

### Deterministic safety injection

For regression demonstrations, `POST /api/runs` accepts:

```json
{"failure_mode":"timeout_before_effect","ambiguous_outcomes":1}
```

Supported modes include `timeout_before_effect`, `timeout_after_effect`, `repeated_ambiguous_outcomes`, and `unresolved`. Repeated ambiguity is bounded by `MAX_RETRIES`; unresolved runs become `needs_review` and cannot pass verification.

## Two-minute demo

1. Start the server and open the dashboard.
2. Click **Run recovery**.
3. Show the summary: 20 orders and 60 effects.
4. Point to order 13 in the order grid and the timeline event `timeout_ambiguous`.
5. Highlight `recovery_reconstructed` / reused effect evidence and the zero duplicate count.
6. Show all verification checks passing.
7. Click **Replay learned actions**.
8. Show `lesson_match` and `lesson_applied` in the replay timeline.
9. Refresh or restart the server to demonstrate that SQLite incident memory persists.

## Testing

```bash
python -m pytest -q
node --check app.js
```

The latest verified suite result in this repository is **21 passed, 1 warning**. The warning is the installed Starlette/httpx deprecation warning from the test client compatibility layer. Tests use temporary SQLite files and do not call external services.

## Safety model

- **Idempotency:** each simulated effect has a stable key scoped to run, order, and operation.
- **Reconciliation first:** recovery checks persisted effects before retrying.
- **Duplicate prevention:** same-key requests reuse the existing effect; incompatible request fingerprints are rejected.
- **Event integrity:** SQLite triggers reject updates and deletes on execution events.
- **Persistence:** runs, effects, incidents, and lessons survive process restart in SQLite.
- **Verified learning:** only `verified=1` lessons with all four matching dimensions are reusable.
- **Bounded recovery:** repeated ambiguity stops at the retry limit and transitions to `needs_review`.
- **No false success:** incomplete or unresolved state fails verification rather than being reported as completed success.

## Screenshots and media

No screenshots or GIF are committed yet. The available execution environment did not provide a verified browser screenshot capture path, so this repository intentionally does not include fabricated images or demo media.

To capture genuine media manually:

1. Run the local server.
2. Open `http://127.0.0.1:8000` in a browser.
3. Capture the dashboard before and after a run, the order grid, the order 13 timeline, and the replay timeline.
4. Save files under `docs/screenshots/` and link them here with relative paths.

There is no verified public deployment URL at this time, so no Live Demo link is advertised.

## Limitations and roadmap

Current MVP limitations:

- The business workflow is synthetic and intentionally fixed to order processing.
- Recovery runs synchronously in the API process.
- SQLite is suitable for the local demo, not a distributed production deployment.
- No authentication, multi-tenant controls, external connectors, or automatic compensation are included.
- Docker packaging exists but should be built in an environment with Docker before claiming a container build.

Possible next steps:

- Pluggable workflow definitions and operation adapters.
- A durable worker/queue execution model.
- Richer incident classification and root-cause evidence.
- Human approval workflows for destructive compensation.
- Postgres-backed deployments with explicit persistence guarantees.
- Browser-captured regression media and a verified hosted demo.

## Contributing

Open an issue or pull request with a focused description, reproduction steps, and tests for behavior changes. Keep synthetic data and secrets out of commits. Run the test and JavaScript syntax checks before submitting.

## License and acknowledgments

This repository does not currently declare an open-source license. Do not assume permission to reuse the code until a license is added by the project owner.

Built for the OmniRush Frontier Buildathon using OmniRush as the generative AI development tool. All workflow data and business operations in the demo are synthetic.
