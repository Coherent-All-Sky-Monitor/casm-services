import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import App from "./App";
import "./styles.css";
import "./workspace.css";
import { installForegroundActivity } from "./lib/foregroundActivity";
import { installLinkRate } from "./lib/linkRate";
import { installUserInput } from "./lib/userInput";

const container = document.getElementById("root");
if (!container) {
  throw new Error("#root element not found");
}

// Background downloads yield to every page's own requests.
installForegroundActivity();
// The page link's rate, for the waterfalls' first-load split.
installLinkRate();
// Recent input lets the waterfalls' early download refresh.
installUserInput();
createRoot(container).render(
  <StrictMode>
    <BrowserRouter>
      <App />
    </BrowserRouter>
  </StrictMode>,
);
