import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
import { installSprings } from "./motion";
import "framework7-icons/css/framework7-icons.css";
import "@fontsource-variable/inter/opsz.css";
import "./styles/tokens.css";
import "./styles/base.css";
import "./styles/controls.css";
import "./styles/shell.css";
import "./styles/chat.css";
import "./styles/settings.css";

installSprings();

ReactDOM.createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);
