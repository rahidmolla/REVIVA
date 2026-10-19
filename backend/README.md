# REVIVA backend

Self-contained FastAPI MVP using SQLite. Run from the repository root:

```bash
pip install -r backend/requirements.txt
uvicorn backend.app:app --reload
```

The workflow creates 20 orders and three idempotent operations per order. Order 13 simulates a fulfillment timeout after commit; reconstruction verifies the stable effect key, records an incident and verified lesson, and does not duplicate the effect. `POST /api/runs/{id}/replay` applies the verified lesson.
