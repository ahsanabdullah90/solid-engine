import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
import { withRequestGuard } from "./api/requestGuard";
import "./index.css";

window.fetch = withRequestGuard(window.fetch.bind(window));

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);
