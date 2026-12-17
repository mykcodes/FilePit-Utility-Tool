# Backend Service — Universal Digital Utility Workspace

See the root [README.md](../README.md) and [docs/](../docs/) for full architecture, API, security, and development documentation.

## Common Commands (run from `backend/`)

```powershell
# Activate virtual environment
.\.venv\Scripts\Activate.ps1

# Copy configuration template
Copy-Item .env.example .env

# Run API server
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload

# Run dedicated background worker
python -m app.workers.worker

# Run Alembic migrations
alembic upgrade head

# Run automated tests
pytest -v -rs
```
