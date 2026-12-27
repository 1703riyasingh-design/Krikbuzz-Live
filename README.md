# Krikbuzz Live — Full Stack Cricket Match Centre

A runnable full-stack implementation of the India AI Open Round 2 brief.
Real-time cricket match simulator with live scoreboard, ball-by-ball commentary, fan predictions, leaderboard, chat and AI match assistant.

## Included
- React + Vite mobile-first match centre UI
- FastAPI REST API and JWT authentication (fan/admin roles)
- SQLite persistent storage (WAL mode; suitable for local demo)
- Always-on demo ball simulator (one delivery every 3 seconds)
- Sequenced ball storage, REST replay and WebSocket delivery
- Predictions, over locking, scoring and leaderboard
- Fan chat, 5 messages / 10 seconds rate limit and moderation
- Optional Gemini integration for chat moderation and grounded Q&A; ball commentary is generated locally to avoid per-delivery API calls
- Health endpoint, docs and quick smoke tests

## Run locally

Requirements: Python 3.10+, Node.js 18+.

### 1. Backend

```bash
cd backend
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS/Linux:
# source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

API docs: http://localhost:8000/docs  
Health: http://localhost:8000/api/health

### 2. Frontend

Open a second terminal:

```bash
cd frontend
npm install
npm run dev
```

Open http://localhost:5173.

### 3. Optional Gemini AI

Set `GEMINI_API_KEY` in the backend process environment. Without a key or when Gemini quota is exhausted, Ask Match answers supported questions from recorded deliveries locally. Ball commentary is always generated locally. Do not put the Gemini key in frontend environment variables.
The default model is `gemini-3.5-flash-lite`. Retired `gemini-2.5-flash` and `gemini-2.0-flash` settings are automatically mapped to this replacement. Restart the backend after changing its environment.

PowerShell example:

```powershell
$env:GEMINI_API_KEY="your-key"
$env:JWT_SECRET="use-a-long-random-secret"
uvicorn app.main:app --reload
```

## First admin

Signup normally creates a `fan`. To create the first admin for a local demo, use SQLite:

```sql
UPDATE users SET role='admin' WHERE email='your-email@example.com';
```

Then sign out and sign in again so the new token contains the admin role. Admin-only endpoint: `POST /api/matches/demo/simulate`.

## API contract

- `GET /api/health`
- `POST /api/auth/signup` `{email,password,name}`
- `POST /api/auth/login` `{email,password}`
- `GET /api/matches`
- `GET /api/matches/active`
- `GET /api/matches/{id}/balls?since=<seq>`
- `GET /api/matches/{id}/score`
- `WS /ws?matchId=<id>&since=<seq>`
- `POST /api/matches/{id}/predictions` `{innings,over,bucket}`
- `GET /api/matches/{id}/leaderboard`
- `POST /api/matches/{id}/chat` `{text}`
- `GET /api/matches/{id}/chat`
- `POST /api/matches/{id}/ask` `{question}`
- `POST /api/matches/{id}/simulate` (admin only)

## Important implementation notes / honest limitations

1. The simulator is a demo generator, not a real cricket data provider. It produces synthetic matches continuously; completed matches and their history are retained while the next match is created as `demo-2`, `demo-3`, and so on. The frontend follows `GET /api/matches/active`.
2. SQLite is used for zero-setup local evaluation. For production or high concurrency, migrate to PostgreSQL and add Redis pub/sub for multi-instance WebSocket fan-out.
3. The in-process WebSocket hub is single-instance. It is not sufficient for the evaluation's 50-client/1-second target across multiple server instances without load testing and Redis coordination.
4. The WebSocket endpoint replays persisted balls after `since` before receiving live events. For strict no-gap replay/live handoff under concurrent writes, use a per-match event lock or Redis stream cursor in production.
5. Gemini is only called for chat moderation and Ask Match. Ball commentary is generated locally, so deliveries never wait for Gemini.
6. The included moderation has a deterministic local fallback and optional Gemini check. For production, use a dedicated moderation policy/service and stronger abuse classification.
7. Do not deploy with the default JWT secret. Configure HTTPS, secure secrets, database backups, request logging, and rate limiting at the edge.

## Smoke test

```bash
curl http://localhost:8000/api/health
curl http://localhost:8000/api/matches/demo/balls?since=0
```

Signup example:

```bash
curl -X POST http://localhost:8000/api/auth/signup -H "Content-Type: application/json" -d '{"email":"fan@example.com","password":"strongpass123","name":"Cricket Fan"}'
```

## Project structure

```text
krikbuzz-live/
  backend/app/main.py
  backend/requirements.txt
  frontend/src/main.jsx
  frontend/src/style.css
  frontend/package.json
  README.md
  .env.example
```
