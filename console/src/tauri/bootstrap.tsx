import { createRoot } from "react-dom/client";
import { getCurrentWindow } from "@tauri-apps/api/window";
import "../i18n";
import "../styles/tokens.css";
import DesktopClient from "./DesktopClient";
import PawLiveWindow from "./PawLiveWindow";
import { isTauriRuntime } from "./backendRuntime";

const preventFileNavigation = (event: DragEvent) => {
  if (event.dataTransfer?.types.includes("Files")) event.preventDefault();
};
window.addEventListener("dragover", preventFileNavigation);
window.addEventListener("drop", preventFileNavigation);

// The desktop document never navigates to the host. Its controls and close
// listener stay available during startup, host restarts, and connection loss.
if (
  window.location.pathname.endsWith("/tauri.html") ||
  window.location.pathname.endsWith("/index.html")
) {
  window.history.replaceState(null, "", "/");
}
const pawLive = isTauriRuntime() && getCurrentWindow().label === "pawlive";
if (pawLive) window.history.replaceState(null, "", "/apps/pawlive");
createRoot(document.getElementById("root")!).render(
  pawLive ? <PawLiveWindow /> : <DesktopClient />,
);
