import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
import MoveGate from "./components/MoveGate";
import { withRequestGuard } from "./api/requestGuard";
// The fonts come with the app (licences in public/licenses): nothing is asked of another site.
import "@fontsource/inter/400.css";
import "@fontsource/inter/500.css";
import "@fontsource/inter/600.css";
import "@fontsource/inter/700.css";
import "@fontsource/jetbrains-mono/400.css";
import "@fontsource/jetbrains-mono/500.css";
import "@fontsource/jetbrains-mono/600.css";
import "@fontsource/plus-jakarta-sans/600.css";
import "@fontsource/plus-jakarta-sans/700.css";
import "@fontsource/plus-jakarta-sans/800.css";
import "./index.css";

window.fetch = withRequestGuard(window.fetch.bind(window));

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <MoveGate>
      <App />
    </MoveGate>
  </React.StrictMode>
);
