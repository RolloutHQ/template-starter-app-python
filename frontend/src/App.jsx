import "@rollout/link-react/style.css";
import { useCallback, useEffect, useState } from "react";
import { CredentialsManager, RolloutLinkProvider } from "@rollout/link-react";
import "./App.css";

const rolloutTokenEndpoint =
  import.meta.env.VITE_ROLLOUT_TOKEN_URL || "/rollout-token";
const SUBSCRIPTION_EVENTS = ["peopleCreated", "peopleUpdated"];

async function fetchJson(path, options) {
  const response = await fetch(path, {
    credentials: "same-origin",
    headers: {
      "Content-Type": "application/json",
      ...(options?.headers || {}),
    },
    ...options,
  });

  if (!response.ok) {
    const text = await response.text();
    throw new Error(
      `Request failed (${response.status})${text ? `: ${text}` : ""}`
    );
  }

  if (response.status === 204) {
    return null;
  }

  const contentType = response.headers.get("content-type") || "";
  if (contentType.includes("application/json")) {
    return response.json();
  }

  return response.text();
}

async function requestRolloutToken(consumerKey) {
  const url = new URL(rolloutTokenEndpoint, window.location.origin);
  if (consumerKey) {
    url.searchParams.set("consumerKey", consumerKey);
  }

  const payload = await fetchJson(url.toString());
  if (payload?.token) {
    return payload.token;
  }
  if (payload?.error) {
    throw new Error(payload.error);
  }
  throw new Error("Token response missing `token` field");
}

export default function App() {
  const [error, setError] = useState(null);
  const [info, setInfo] = useState("");
  const [webhookUrl, setWebhookUrl] = useState("");
  const [webhookUrlStatus, setWebhookUrlStatus] = useState("");
  const [receivedWebhooks, setReceivedWebhooks] = useState([]);
  const [isSavingWebhookUrl, setIsSavingWebhookUrl] = useState(false);
  const [isFetchingEvents, setIsFetchingEvents] = useState(false);

  const loadWebhookUrl = useCallback(async () => {
    try {
      const data = await fetchJson("/api/session/webhook-target");
      if (data?.webhookTarget) {
        setWebhookUrl(data.webhookTarget);
        setWebhookUrlStatus("");
      }
    } catch (err) {
      // silently ignore, user can type manually
      console.error("Failed to load webhook target", err);
    }
  }, []);

  const loadReceivedWebhooks = useCallback(async () => {
    setIsFetchingEvents(true);
    try {
      const data = await fetchJson("/api/received-webhooks");
      setReceivedWebhooks(Array.isArray(data) ? data : []);
    } catch (err) {
      console.error("Failed to fetch received webhooks", err);
      setError(err);
    } finally {
      setIsFetchingEvents(false);
    }
  }, []);

  useEffect(() => {
    loadWebhookUrl();
    loadReceivedWebhooks();
  }, [loadWebhookUrl, loadReceivedWebhooks]);

  const saveWebhookUrl = useCallback(
    async (nextUrl) => {
      const trimmed = nextUrl.trim();
      if (!trimmed) {
        setWebhookUrlStatus("Webhook URL cannot be empty.");
        return;
      }
      setIsSavingWebhookUrl(true);
      setWebhookUrlStatus("");
      try {
        await fetchJson("/api/session/webhook-target", {
          method: "POST",
          body: JSON.stringify({ webhookTarget: trimmed }),
        });
        setWebhookUrlStatus("Webhook URL saved for this session.");
      } catch (err) {
        console.error("Failed to save webhook target", err);
        setWebhookUrlStatus(err.message);
      } finally {
        setIsSavingWebhookUrl(false);
      }
    },
    []
  );

  const fetchToken = useCallback(async () => {
    try {
      setError(null);
      return await requestRolloutToken();
    } catch (err) {
      setError(err);
      throw err;
    }
  }, []);

  const subscribeToWebhooks = useCallback(
    async (credential) => {
      if (!credential?.id) {
        return;
      }
      const trimmedUrl = webhookUrl.trim();
      if (!trimmedUrl) {
        setInfo("Please enter a webhook URL before connecting Lofty.");
        return;
      }

      try {
        setInfo(`Subscribing ${credential.id} to webhook events…`);
        for (const event of SUBSCRIPTION_EVENTS) {
          await fetchJson("/api/webhooks", {
            method: "POST",
            body: JSON.stringify({
              url: trimmedUrl,
              event,
              credentialId: credential.id,
            }),
          });
        }
        setError(null);
        setInfo("Webhook subscriptions created successfully.");
        await loadReceivedWebhooks();
      } catch (err) {
        console.error("Failed to create webhook subscriptions", err);
        setError(err);
        setInfo("");
      }
    },
    [webhookUrl, loadReceivedWebhooks]
  );

  const handleCredentialAdded = useCallback(
    async (credential) => {
      if (credential?.appKey === "lofty") {
        await subscribeToWebhooks(credential);
      }
    },
    [subscribeToWebhooks]
  );

  return (
    <div className="app-shell">
      <header>
        <h1>Rollout Lofty Webhooks</h1>
        <p>
          Connect Lofty via Rollout Link, set your webhook URL, and view incoming
          events captured by the backend.
        </p>
      </header>

      <section className="card">
        <h2>Webhook Target</h2>
        <p className="hint">
          Enter the publicly reachable URL that should receive Rollout webhook
          events (for example, your ngrok tunnel).
        </p>
        <form
          onSubmit={(event) => {
            event.preventDefault();
            saveWebhookUrl(webhookUrl);
          }}
          className="webhook-form"
        >
          <input
            type="url"
            value={webhookUrl}
            onChange={(event) => setWebhookUrl(event.target.value)}
            placeholder="https://example.ngrok-free.app/webhooks"
            required
          />
          <button type="submit" disabled={isSavingWebhookUrl}>
            {isSavingWebhookUrl ? "Saving…" : "Save Webhook URL"}
          </button>
        </form>
        {webhookUrlStatus && <p className="status">{webhookUrlStatus}</p>}
      </section>

      <section className="card">
        <h2>Connect Lofty</h2>
        <p className="hint">
          Use Rollout Link below to connect Lofty. The backend automatically
          subscribes the credential to People Created &amp; Updated events using the
          webhook URL above.
        </p>
        {error && <p className="error">{error.message}</p>}
        {info && <p className="status">{info}</p>}
        <RolloutLinkProvider token={fetchToken}>
          <CredentialsManager
            includeData
            onCredentialAdded={handleCredentialAdded}
            shouldRenderConnector={(connector) => connector.appKey === "lofty"}
          />
        </RolloutLinkProvider>
      </section>

      <section className="card">
        <header className="card-header">
          <h2>Received Webhook Events</h2>
          <button type="button" onClick={loadReceivedWebhooks} disabled={isFetchingEvents}>
            {isFetchingEvents ? "Refreshing…" : "Refresh"}
          </button>
        </header>
        {receivedWebhooks.length === 0 ? (
          <p className="hint">No webhook payloads captured yet.</p>
        ) : (
          <ul className="webhook-list">
            {receivedWebhooks.map((event) => (
              <li key={event.id}>
                <div className="webhook-meta">
                  <strong>{event.body?.event || "Unknown event"}</strong>
                  <span>
                    {event.receivedAt
                      ? new Date(event.receivedAt).toLocaleString()
                      : ""}
                  </span>
                </div>
                <details>
                  <summary>Payload</summary>
                  <pre>{JSON.stringify(event.body, null, 2)}</pre>
                </details>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
