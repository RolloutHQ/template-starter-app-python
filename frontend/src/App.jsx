import "@rollout/link-react/style.css";
import { useCallback, useState } from "react";
import { RolloutLinkProvider, CredentialsManager } from "@rollout/link-react";

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || "";

async function requestRolloutToken() {
  const response = await fetch(`${API_BASE_URL}/api/rollout/token`);

  if (!response.ok) {
    throw new Error(`Token request failed with status ${response.status}`);
  }

  const payload = await response.json();
  if (!payload.token) {
    throw new Error("Token response missing `token` field");
  }

  return payload.token;
}

export default function App() {
  const [error, setError] = useState(null);

  const fetchToken = useCallback(async () => {
    try {
      setError(null);
      return await requestRolloutToken();
    } catch (err) {
      setError(err);
      throw err;
    }
  }, []);

  const handleCredentialAdded = useCallback((credentialData) => {
    // eslint-disable-next-line no-console
    console.log("New credential added payload:", credentialData);
  }, []);

  return (
    <div className="app-shell">
      <header>
        <h1>Rollout Demo</h1>
      </header>
      <main>
        {error && <p className="error">{error.message}</p>}
        <RolloutLinkProvider token={fetchToken}>
          <CredentialsManager
            includeData
            onCredentialAdded={handleCredentialAdded}
            shouldRenderConnector={(connector) => connector.appKey === "lofty"}
          />
        </RolloutLinkProvider>
      </main>
    </div>
  );
}
