# Rollout Webhooks Demo (Flask + Vite)

This template pairs a Flask backend with a Vite-powered React UI to exercise Rollout Link, credential management, and webhook subscriptions. The backend proxies Rollout API traffic, manages session-scoped secrets, and captures incoming webhooks so the client can display them.

## Project layout

- `backend/` – Flask API service with session + webhook storage (SQLite)
- `frontend/` – React app bootstrapped with Vite and `@rollout/link-react`
- `backend/.env.example` – environment variable template for local development

## Prerequisites

- Python 3.10+
- Node.js 18+ with npm
- Rollout client credentials (client ID & secret)

## Getting started

### 1. Configure environment

Copy the example file and populate the required values:

```bash
cd backend
cp .env.example .env
```

At minimum provide:

- `ROLLOUT_CLIENT_ID`, `ROLLOUT_CLIENT_SECRET`
- `SESSION_SECRET` (use a long random string)

Optional knobs include:

- `ROLLOUT_CONSUMER_KEY` – default consumer key when the UI field is blank (`demo-consumer` by default)
- `DEFAULT_WEBHOOK_TARGET` – URL Rollout should hit (update when using ngrok)
- `ALLOWED_ORIGINS` – comma-separated list of origins allowed to call the API (`http://localhost:5173` by default)
- `ROLLOUT_API_BASE`, `ROLLOUT_CRM_API_BASE` – override Rollout endpoints if needed

Session state and received webhooks persist in SQLite files (`SESSION_DB_PATH`, `WEBHOOK_DB_PATH`, defaulting to `./session-data/...`). The tables are created automatically.

### 2. Run the backend

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python3 app.py
```

The API listens on `http://127.0.0.1:4567` (configurable via `PORT`).

Key routes:

- `GET /healthz` – health check
- `GET /rollout-token` – issue Rollout tokens using the credentials from `.env`
- `GET /api/credentials` – proxy to Rollout credential list
- `GET /api/webhooks` – list webhook subscriptions for a credential
- `POST /api/webhooks` – create a webhook subscription
- `DELETE /api/webhooks/:id` – remove a webhook subscription
- `POST /webhooks` – ingest Rollout webhook payloads into the local log
- Session helpers under `/api/session/*` for webhook target and consumer key
- `GET|DELETE /api/received-webhooks` – view or clear captured webhook payloads

### 3. Run the frontend

```bash
cd frontend
npm install
npm run dev
```

Visit `http://127.0.0.1:5173`. The UI asks for two things:

1. A webhook URL (usually your ngrok tunnel plus `/webhooks`)
2. A Lofty connection through Rollout Link

Once Lofty connects, the UI calls the backend to subscribe the credential to the `peopleCreated` and `peopleUpdated` events and shows any payloads the backend captures.

## Webhooks in local development

The UI lets you enter a webhook target per browser session. For local testing, expose your backend with a tunnel (for example):

```bash
ngrok http 4567
```

Copy the HTTPS URL from ngrok (e.g. `https://abc123.ngrok-free.app`) and append `/webhooks`. Set that URL either:

1. In the “Webhook Target” section of the UI, or
2. In `.env` as `DEFAULT_WEBHOOK_TARGET`.

Incoming payloads are persisted (up to `MAX_RECEIVED_WEBHOOKS`) and rendered in the “Received Webhook Events” accordion.

## Building for production

Build the client with:

```bash
cd frontend
npm run build
```

This produces `frontend/dist`. Serve it behind your own web server or configure Flask/your hosting platform to serve the static assets. The backend has no build step—deploy it as a standard Flask application after installing `requirements.txt`.

## Useful scripts

- `python3 -m py_compile backend/app.py` – quick syntax check
- `npm run build` – production build of the React app

Feel free to extend the API surface or UI to cover additional Rollout flows.
