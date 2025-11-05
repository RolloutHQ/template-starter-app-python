import json
import logging
import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Optional
from uuid import uuid4

import jwt
import requests
from dotenv import load_dotenv
from flask import Flask, Response, g, jsonify, make_response, request


DEFAULT_ACCORDION_STATE = {
    "connectProvider": True,
    "connectedCredentials": True,
    "webhookTarget": True,
    "webhookSubscriptions": True,
    "receivedWebhooks": True,
}

SESSION_COOKIE_NAME = "rollout.sid"


class RolloutAPIError(RuntimeError):
    def __init__(self, message: str, *, status_code: Optional[int] = None, body: Optional[str] = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.body = body


class SessionData(dict):
    def __init__(self, initial: Optional[Dict[str, Any]] = None, *, sid: str, new: bool = False):
        super().__init__(initial or {})
        self.sid = sid
        self.new = new
        self.modified = False

    def _mark_modified(self) -> None:
        self.modified = True

    def __setitem__(self, key, value):
        self._mark_modified()
        super().__setitem__(key, value)

    def __delitem__(self, key):
        self._mark_modified()
        super().__delitem__(key)

    def clear(self):
        if self:
            self._mark_modified()
        super().clear()

    def pop(self, key, default=None):
        if key in self:
            self._mark_modified()
        return super().pop(key, default)

    def popitem(self):
        self._mark_modified()
        return super().popitem()

    def setdefault(self, key, default=None):
        if key not in self:
            self._mark_modified()
        return super().setdefault(key, default)

    def update(self, *args, **kwargs):
        if args or kwargs:
            self._mark_modified()
        super().update(*args, **kwargs)


class SessionStore:
    def __init__(self, db_path: Path, max_age_ms: int):
        self.db_path = db_path
        self.max_age_ms = max_age_ms
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    sid TEXT PRIMARY KEY,
                    data TEXT NOT NULL,
                    expires_at INTEGER NOT NULL
                )
                """
            )

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def load(self, sid: str) -> Optional[Dict[str, Any]]:
        now_ms = int(time.time() * 1000)
        with self._connect() as conn:
            row = conn.execute("SELECT data, expires_at FROM sessions WHERE sid = ?", (sid,)).fetchone()
            if not row:
                return None
            if row["expires_at"] <= now_ms:
                conn.execute("DELETE FROM sessions WHERE sid = ?", (sid,))
                return None
            return json.loads(row["data"])

    def save(self, sid: str, data: Dict[str, Any]) -> None:
        expires_at = int(time.time() * 1000) + self.max_age_ms
        encoded = json.dumps(data)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO sessions (sid, data, expires_at)
                VALUES (?, ?, ?)
                ON CONFLICT(sid) DO UPDATE SET
                    data = excluded.data,
                    expires_at = excluded.expires_at
                """,
                (sid, encoded, expires_at),
            )
            conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (int(time.time() * 1000),))

    def touch(self, sid: str) -> None:
        expires_at = int(time.time() * 1000) + self.max_age_ms
        with self._connect() as conn:
            conn.execute("UPDATE sessions SET expires_at = ? WHERE sid = ?", (expires_at, sid))

    def delete(self, sid: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM sessions WHERE sid = ?", (sid,))


class WebhookStore:
    def __init__(self, db_path: Path, max_records: int):
        self.db_path = db_path
        self.max_records = max_records
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS received_webhooks (
                    id TEXT PRIMARY KEY,
                    received_at TEXT NOT NULL,
                    headers TEXT NOT NULL,
                    body TEXT NOT NULL
                )
                """
            )

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def add(self, record: Dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO received_webhooks (id, received_at, headers, body)
                VALUES (:id, :received_at, :headers, :body)
                ON CONFLICT(id) DO UPDATE SET
                    received_at = excluded.received_at,
                    headers = excluded.headers,
                    body = excluded.body
                """,
                {
                    "id": record["id"],
                    "received_at": record["receivedAt"],
                    "headers": json.dumps(record.get("headers", {})),
                    "body": json.dumps(record.get("body")),
                },
            )
            conn.execute(
                """
                DELETE FROM received_webhooks
                WHERE id NOT IN (
                    SELECT id FROM received_webhooks
                    ORDER BY received_at DESC
                    LIMIT ?
                )
                """,
                (self.max_records,),
            )

    def all(self, limit: Optional[int] = None) -> Iterable[Dict[str, Any]]:
        limit = limit or self.max_records
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, received_at, headers, body
                FROM received_webhooks
                ORDER BY received_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        for row in rows:
            yield {
                "id": row["id"],
                "receivedAt": row["received_at"],
                "headers": json.loads(row["headers"]),
                "body": json.loads(row["body"]),
            }

    def clear(self) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM received_webhooks")


def sanitize_string(value: Optional[str]) -> Optional[str]:
    if not isinstance(value, str):
        return None
    trimmed = value.strip()
    return trimmed if trimmed else None


def sanitize_consumer_key(value: Optional[str]) -> Optional[str]:
    return sanitize_string(value)


def sanitize_client_id(value: Optional[str]) -> Optional[str]:
    return sanitize_string(value)


def sanitize_client_secret(value: Optional[str]) -> Optional[str]:
    return sanitize_string(value)


def normalize_accordion_state(state: Optional[Dict[str, Any]]) -> Dict[str, bool]:
    normalized = dict(DEFAULT_ACCORDION_STATE)
    if state and isinstance(state, dict):
        for key in DEFAULT_ACCORDION_STATE:
            if isinstance(state.get(key), bool):
                normalized[key] = state[key]
    return normalized


def build_app_logger() -> logging.Logger:
    logger = logging.getLogger("rollout-webhooks")
    if not logger.handlers:
        handler = logging.StreamHandler()
        formatter = logging.Formatter("[%(asctime)s] %(levelname)s in %(module)s: %(message)s")
        handler.setFormatter(formatter)
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
    return logger


def create_app() -> Flask:
    load_dotenv()

    app = Flask(__name__)
    app.logger = build_app_logger()

    port = int(os.getenv("PORT", "4567"))

    rollout_api_base = os.getenv("ROLLOUT_API_BASE", "https://universal.rollout.com/api").rstrip("/")
    rollout_crm_api_base = os.getenv("ROLLOUT_CRM_API_BASE", "https://crm.universal.rollout.com/api").rstrip("/")
    env_client_id = sanitize_client_id(os.getenv("ROLLOUT_CLIENT_ID"))
    env_client_secret = sanitize_client_secret(os.getenv("ROLLOUT_CLIENT_SECRET"))
    if not env_client_id or not env_client_secret:
        raise RuntimeError(
            "ROLLOUT_CLIENT_ID and ROLLOUT_CLIENT_SECRET must be defined in the environment"
        )
    default_consumer_key = os.getenv("ROLLOUT_CONSUMER_KEY", "demo-consumer")
    token_ttl_secs = int(os.getenv("ROLLOUT_TOKEN_TTL_SECS", "3600"))
    default_webhook_target = os.getenv("DEFAULT_WEBHOOK_TARGET", "https://rollout-webhooks-demo.onrender.com/webhooks")
    max_received_webhooks = int(os.getenv("MAX_RECEIVED_WEBHOOKS", "100"))
    session_secret = os.getenv("SESSION_SECRET", "rollout-demo-secret")
    session_max_age_ms = int(os.getenv("SESSION_MAX_AGE_MS", str(12 * 60 * 60 * 1000)))
    session_db_path = Path(os.getenv("SESSION_DB_PATH", "./session-data/sessions.sqlite"))
    webhook_db_path = Path(os.getenv("WEBHOOK_DB_PATH", "./session-data/webhooks.sqlite"))
    api_timeout = float(os.getenv("ROLLOUT_API_TIMEOUT_SECONDS", "15"))
    allowed_origins_env = os.getenv("ALLOWED_ORIGINS", "http://localhost:5173")
    allowed_origins = [origin.strip() for origin in allowed_origins_env.split(",") if origin.strip()]
    if not allowed_origins:
        allowed_origins = ["http://localhost:5173"]

    cookie_secure = os.getenv("FLASK_ENV") == "production" or os.getenv("NODE_ENV") == "production"

    session_store = SessionStore(session_db_path, max_age_ms=session_max_age_ms)
    webhook_store = WebhookStore(webhook_db_path, max_records=max_received_webhooks)
    http_session = requests.Session()

    app.config.update(
        PORT=port,
        SESSION_SECRET=session_secret,
        TOKEN_TTL_SECS=token_ttl_secs,
        DEFAULT_CONSUMER_KEY=default_consumer_key,
        DEFAULT_WEBHOOK_TARGET=default_webhook_target,
        ROLLOUT_API_BASE=rollout_api_base,
        ROLLOUT_CRM_API_BASE=rollout_crm_api_base,
        SESSION_MAX_AGE_MS=session_max_age_ms,
        COOKIE_SECURE=cookie_secure,
        API_TIMEOUT=api_timeout,
        ALLOWED_ORIGINS=allowed_origins,
        ROLLOUT_CLIENT_ID=env_client_id,
        ROLLOUT_CLIENT_SECRET=env_client_secret,
    )

    def resolve_consumer_key(override: Optional[str] = None) -> str:
        sanitized_override = sanitize_consumer_key(override)
        if sanitized_override:
            return sanitized_override
        session_key = sanitize_consumer_key(g.session.get("consumerKey"))
        if session_key:
            return session_key
        return app.config["DEFAULT_CONSUMER_KEY"]

    def get_session_rollout_credentials() -> Optional[Dict[str, str]]:
        stored = g.session.get("rolloutClientCredentials")
        if not isinstance(stored, dict):
            return None
        client_id = sanitize_client_id(stored.get("clientId"))
        client_secret = sanitize_client_secret(stored.get("clientSecret"))
        if client_id and client_secret:
            return {"clientId": client_id, "clientSecret": client_secret}
        return None

    def require_rollout_credentials() -> Dict[str, str]:
        credentials = get_session_rollout_credentials()
        if credentials:
            return credentials
        return {"clientId": env_client_id, "clientSecret": env_client_secret}

    def create_rollout_token(consumer_key: str) -> str:
        credentials = require_rollout_credentials()
        now_secs = int(time.time())
        payload = {
            "iss": credentials["clientId"],
            "sub": consumer_key,
            "iat": now_secs,
            "exp": now_secs + app.config["TOKEN_TTL_SECS"],
        }
        return jwt.encode(payload, credentials["clientSecret"], algorithm="HS512")

    def call_rollout_api(
        *,
        base_url: str,
        path: str,
        method: str = "GET",
        params: Optional[Dict[str, Any]] = None,
        body: Optional[Dict[str, Any]] = None,
        consumer_key: Optional[str] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> Any:
        token_consumer_key = resolve_consumer_key(consumer_key)
        token = create_rollout_token(token_consumer_key)
        sanitized_path = path[1:] if path.startswith("/") else path
        url = f"{base_url}/{sanitized_path}"

        app.logger.info("[Rollout API] %s %s", method, url)
        if body is not None:
            app.logger.debug("[Rollout API] Payload: %s", body)

        request_headers = {"Authorization": f"Bearer {token}"}
        if headers:
            request_headers.update(headers)

        try:
            response = http_session.request(
                method=method,
                url=url,
                params={k: v for k, v in (params or {}).items() if v is not None},
                json=body,
                headers=request_headers,
                timeout=app.config["API_TIMEOUT"],
            )
        except requests.RequestException as exc:
            raise RolloutAPIError(f"Rollout API request failed: {exc}") from exc

        if not response.ok:
            raise RolloutAPIError(
                f"Rollout API request failed with status {response.status_code}",
                status_code=response.status_code,
                body=response.text,
            )

        content_type = response.headers.get("content-type", "")
        if "application/json" in content_type:
            return response.json()
        return response.text

    def apply_cors_headers(resp: Response) -> Response:
        origin = request.headers.get("Origin")
        if origin and origin in allowed_origins:
            resp.headers["Access-Control-Allow-Origin"] = origin
            resp.headers["Vary"] = resp.headers.get("Vary", "")
            if "Origin" not in resp.headers["Vary"]:
                resp.headers["Vary"] = (resp.headers["Vary"] + ", Origin").strip(", ")
        elif not origin and allowed_origins:
            resp.headers["Access-Control-Allow-Origin"] = allowed_origins[0]
        resp.headers["Access-Control-Allow-Credentials"] = "true"
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
        resp.headers["Access-Control-Allow-Methods"] = "GET,POST,DELETE,OPTIONS"
        return resp

    @app.before_request
    def load_session_and_handle_options():
        if request.method == "OPTIONS":
            return apply_cors_headers(make_response(("", 204)))

        sid = request.cookies.get(SESSION_COOKIE_NAME)
        session_data = None
        if sid:
            session_data = session_store.load(sid)
        if not sid or session_data is None:
            sid = uuid4().hex
            session_data = {}
            session = SessionData(session_data, sid=sid, new=True)
        else:
            session = SessionData(session_data, sid=sid, new=False)
        g.session = session

    @app.after_request
    def persist_session(response: Response):
        if hasattr(g, "session"):
            session: SessionData = g.session
            if session.modified or session.new:
                session_store.save(session.sid, dict(session))
            else:
                session_store.touch(session.sid)
            response.set_cookie(
                SESSION_COOKIE_NAME,
                session.sid,
                max_age=app.config["SESSION_MAX_AGE_MS"] // 1000,
                httponly=True,
                secure=app.config["COOKIE_SECURE"],
                samesite="Lax",
            )
        return apply_cors_headers(response)

    @app.before_request
    def log_request():
        app.logger.info("[Server] %s %s", request.method, request.path)

    @app.route("/healthz", methods=["GET"])
    def health_check():
        return jsonify({"status": "ok"})

    @app.route("/rollout-token", methods=["GET"])
    def rollout_token():
        try:
            consumer_key = resolve_consumer_key(request.args.get("consumerKey"))
            token = create_rollout_token(consumer_key)
            now_secs = int(time.time())
            expires_at = now_secs + app.config["TOKEN_TTL_SECS"]
            return jsonify({"token": token, "expiresAt": expires_at})
        except RolloutAPIError as err:
            status = err.status_code or 500
            message = str(err) if status == 401 else "Unexpected error generating Rollout token"
            return jsonify({"error": message}), status
        except Exception as exc:
            app.logger.exception("Error generating Rollout token: %s", exc)
            return jsonify({"error": "Unexpected error generating Rollout token"}), 500

    @app.route("/api/credentials", methods=["GET"])
    def list_credentials():
        try:
            data = call_rollout_api(
                base_url=rollout_api_base,
                path="/credentials",
                params={
                    "includeProfile": "true",
                    "includeData": "true",
                },
                consumer_key=request.args.get("consumerKey"),
            )
            return jsonify(data)
        except RolloutAPIError as err:
            if err.status_code == 404:
                return jsonify([])
            app.logger.exception("Failed to fetch credentials: %s", err)
            return (
                jsonify(
                    {
                        "error": "Failed to fetch credentials",
                        "details": err.body,
                        "message": str(err),
                    }
                ),
                err.status_code or 500,
            )

    @app.route("/api/webhooks", methods=["GET"])
    def list_webhooks():
        credential_id = request.args.get("credentialId")
        if not credential_id:
            return jsonify({"error": "credentialId query parameter is required"}), 400
        try:
            data = call_rollout_api(
                base_url=rollout_crm_api_base,
                path="/webhooks",
                params={
                    "offset": request.args.get("offset"),
                    "limit": request.args.get("limit"),
                    "next": request.args.get("next"),
                },
                consumer_key=request.args.get("consumerKey"),
                headers={"x-rollout-credential-id": credential_id},
            )
            return jsonify(data)
        except RolloutAPIError as err:
            if err.status_code == 404:
                return jsonify([])
            app.logger.exception("Failed to fetch webhooks: %s", err)
            return (
                jsonify(
                    {
                        "error": "Failed to fetch webhooks",
                        "details": err.body,
                        "message": str(err),
                    }
                ),
                err.status_code or 500,
            )

    @app.route("/api/webhooks", methods=["POST"])
    def create_webhook():
        payload = request.get_json(silent=True) or {}
        url_value = payload.get("url") or app.config["DEFAULT_WEBHOOK_TARGET"]
        event = payload.get("event")
        credential_id = payload.get("credentialId")
        filters = payload.get("filters")
        consumer_key = payload.get("consumerKey")

        if not url_value or not event:
            return jsonify({"error": "Webhook url and event are required"}), 400
        if not credential_id:
            return jsonify({"error": "Webhook credentialId is required"}), 400

        body = {"url": url_value, "event": event}
        if isinstance(filters, dict) and filters:
            body["filters"] = filters

        try:
            data = call_rollout_api(
                base_url=rollout_crm_api_base,
                path="/webhooks",
                method="POST",
                body=body,
                consumer_key=consumer_key,
                headers={"x-rollout-credential-id": credential_id},
            )
            return jsonify(data), 201
        except RolloutAPIError as err:
            app.logger.exception("Failed to create webhook: %s", err)
            return (
                jsonify(
                    {
                        "error": "Failed to create webhook",
                        "details": err.body,
                        "message": str(err),
                    }
                ),
                err.status_code or 500,
            )

    @app.route("/api/webhooks/<webhook_id>", methods=["DELETE"])
    def delete_webhook(webhook_id: str):
        if not webhook_id:
            return jsonify({"error": "Webhook id is required"}), 400
        credential_id = request.args.get("credentialId")
        if not credential_id:
            return jsonify({"error": "credentialId query parameter is required"}), 400
        try:
            call_rollout_api(
                base_url=rollout_crm_api_base,
                path=f"/webhooks/{webhook_id}",
                method="DELETE",
                consumer_key=request.args.get("consumerKey"),
                headers={"x-rollout-credential-id": credential_id},
            )
            return ("", 204)
        except RolloutAPIError as err:
            app.logger.exception("Failed to delete webhook: %s", err)
            return (
                jsonify(
                    {
                        "error": "Failed to delete webhook",
                        "details": err.body,
                        "message": str(err),
                    }
                ),
                err.status_code or 500,
            )

    @app.route("/api/session/rollout-client", methods=["GET"])
    def get_rollout_client_session():
        return jsonify(
            {
                "configured": True,
                "clientId": env_client_id,
                "updatedAt": None,
                "defaultClientId": env_client_id,
            }
        )

    @app.route("/api/session/rollout-client", methods=["POST", "DELETE"])
    def rollout_client_session_read_only():
        return jsonify({"error": "Client credentials are managed via environment variables"}), 405

    @app.route("/api/session/consumer-key", methods=["GET"])
    def get_consumer_key():
        stored = sanitize_consumer_key(g.session.get("consumerKey"))
        return jsonify(
            {
                "consumerKey": stored or "",
                "effectiveConsumerKey": stored or resolve_consumer_key(),
            }
        )

    @app.route("/api/session/consumer-key", methods=["POST"])
    def set_consumer_key():
        payload = request.get_json(silent=True) or {}
        consumer_key = payload.get("consumerKey")
        if consumer_key not in (None, "") and not isinstance(consumer_key, str):
            return jsonify({"error": "consumerKey must be a string, null, or undefined"}), 400
        sanitized = sanitize_consumer_key(consumer_key)
        if sanitized:
            g.session["consumerKey"] = sanitized
        else:
            g.session.pop("consumerKey", None)
        return jsonify(
            {
                "consumerKey": sanitized or "",
                "effectiveConsumerKey": resolve_consumer_key(),
            }
        )

    @app.route("/api/session/accordion", methods=["GET"])
    def get_accordion_state():
        stored = g.session.get("accordionState")
        return jsonify({"accordionState": normalize_accordion_state(stored)})

    @app.route("/api/session/accordion", methods=["POST"])
    def set_accordion_state():
        payload = request.get_json(silent=True) or {}
        accordion_state = payload.get("accordionState")
        if not isinstance(accordion_state, dict):
            return jsonify({"error": "accordionState must be an object containing booleans"}), 400
        normalized = normalize_accordion_state(accordion_state)
        g.session["accordionState"] = normalized
        return jsonify({"accordionState": normalized})

    @app.route("/api/session/webhook-target", methods=["GET"])
    def get_webhook_target():
        stored = g.session.get("webhookTarget")
        if isinstance(stored, str) and stored.strip():
            target = stored.strip()
        else:
            target = app.config["DEFAULT_WEBHOOK_TARGET"]
        return jsonify({"webhookTarget": target})

    @app.route("/api/session/webhook-target", methods=["POST"])
    def set_webhook_target():
        payload = request.get_json(silent=True) or {}
        webhook_target = payload.get("webhookTarget")
        if not isinstance(webhook_target, str):
            return jsonify({"error": "webhookTarget must be a string"}), 400
        g.session["webhookTarget"] = webhook_target.strip()
        return jsonify({"webhookTarget": g.session["webhookTarget"]})

    @app.route("/api/received-webhooks", methods=["GET"])
    def get_received_webhooks():
        return jsonify(list(webhook_store.all()))

    @app.route("/api/received-webhooks", methods=["DELETE"])
    def clear_received_webhooks():
        webhook_store.clear()
        app.logger.info("Cleared received webhook log")
        return ("", 204)

    @app.route("/webhooks", methods=["POST"])
    def handle_webhook():
        try:
            body = request.get_json(force=False, silent=True)
        except Exception:
            body = None
        if body is None:
            raw = request.get_data(as_text=True)
            try:
                body = json.loads(raw)
            except (TypeError, json.JSONDecodeError):
                body = raw
        record = {
            "id": str(uuid4()),
            "receivedAt": datetime.now(timezone.utc).isoformat(),
            "headers": dict(request.headers),
            "body": body,
        }
        app.logger.info("Received Rollout webhook: %s", record["id"])
        webhook_store.add(record)
        return ("", 204)

    return app


def run():
    app = create_app()
    app.run(host="0.0.0.0", port=app.config["PORT"])


if __name__ == "__main__":
    run()
