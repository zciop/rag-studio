import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "@fontsource-variable/inter/index.css";
import "@fontsource-variable/jetbrains-mono/index.css";
import "pretendard/dist/web/variable/pretendardvariable-dynamic-subset.css";
import "../../design/tokens.css";
import "./styles/base.css";
import "./styles/ui.css";
import "./styles/foundation.css";
import { App } from "./App";
import { installSelectEscapeBoundary } from "./components/selectEscape";
import { initTheme } from "./app/theme";

initTheme();
installSelectEscapeBoundary();

const root = document.getElementById("root");
if (!root) throw new Error("#root 요소가 없습니다");
createRoot(root).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
