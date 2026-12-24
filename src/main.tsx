import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./index.css";
import App from "@aeroforge-app";
import { ErrorBoundary } from "./components/common/ErrorBoundary";
import { initializeJobService } from "./lib/jobService";

const root = createRoot(document.getElementById("root")!);
const renderApp = () => {
  root.render(
    <StrictMode>
      <ErrorBoundary>
        <App />
      </ErrorBoundary>
    </StrictMode>
  );
};

// In production, start the built-in OIDC/PKCE flow or finish its callback before
// the panels read the synchronous job service resolution. Demo builds resolve
// immediately. A failed initializer still renders the fail-closed app.
void initializeJobService().then(renderApp, renderApp);
