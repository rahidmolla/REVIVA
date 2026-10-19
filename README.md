# REVIVA

**Every failure teaches. Every recovery proves. Every lesson makes the next run stronger.**

REVIVA is a deterministic workflow recovery demo for the OmniRush Frontier Buildathon. It processes 20 synthetic orders, injects an ambiguous fulfillment timeout after the effect commits on order 13, reconstructs actual state, suppresses a duplicate, independently verifies the final state, and stores a verified lesson for replay.

## Run locally

From the repository root:

```bash
python -m pip install -r backend/requirements.txt
python -m uvicorn backend.app:app --reload
```

Open <http://127.0.0.1:8000>. The FastAPI process serves the dashboard and API together. The local SQLite database is created at `backend/reviva.db` and is ignored by Git.

## Test

```bash
python -m pytest -q
node --check app.js
```

Tests use temporary SQLite databases and make no network calls or external service requests.

## Demo script

1. Click **Run recovery**. The run completes with 60 effects: 20 payments, 20 inventory reservations, and 20 fulfillments.
2. Open the run timeline and locate order 13: `timeout_ambiguous` is followed by reconstruction and `retry suppressed`.
3. Check the verification panel: all checks pass and duplicate side effects are zero.
4. Click **Replay learned actions**. The second run includes `lesson_applied` and does not inject the timeout again.
5. Refresh the page or restart the server. Incident memory remains in SQLite.

## API

- `GET /health`
- `POST /api/runs`
- `GET /api/runs/{run_id}`
- `GET /api/runs/{run_id}/timeline`
- `GET /api/incidents`
- `POST /api/runs/{run_id}/replay`

All business operations are synthetic and deterministic. The MVP intentionally avoids real payments, customer data, external integrations, automatic compensation, and unbounded retries.

### Failure-injection regression cases

`POST /api/runs` accepts optional deterministic controls for safety testing:

```json
{"failure_mode":"timeout_before_effect","ambiguous_outcomes":1}
```

Supported modes include `timeout_before_effect`, `timeout_after_effect`, `repeated_ambiguous_outcomes`, and `unresolved`. Pre-commit ambiguity retries only within `MAX_RETRIES`; an unresolved outcome becomes `needs_review` and cannot pass verification. Post-commit ambiguity is reconciled by idempotency key before any retry.

## Docker

```bash
docker build -t reviva .
docker run --rm -p 8000:8000 reviva
```
