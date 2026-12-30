import { createRoot } from "react-dom/client";
import { initializeConsoleHost } from "./features/platform-web/consoleHost";

const INITIAL_RENDER_TIMEOUT_MS = 3000;

if (typeof window !== "undefined") {
  // Prevent the browser/WebView from navigating away (replacing the whole
  // app) when a file is dropped outside a drop zone like the chat sender.
  // The Tauri window disables native drag-drop interception so OS file
  // drags reach the page as HTML5 drag events; any drop not consumed by a
  // drop zone would otherwise open the file directly. Drop zones stop
  // propagation, so this only sees unhandled drops. Scoped to file drags
  // to keep element drag-and-drop (e.g. queue reordering) untouched.
  const isFileDrag = (e: DragEvent) =>
    !!e.dataTransfer && Array.from(e.dataTransfer.types).includes("Files");
  window.addEventListener("dragover", (e) => {
    if (isFileDrag(e)) e.preventDefault();
  });
  window.addEventListener("drop", (e) => {
    if (isFileDrag(e)) e.preventDefault();
  });

  const originalError = console.error;
  const originalWarn = console.warn;

  console.error = function (...args: unknown[]) {
    const msg = args[0]?.toString() || "";
    if (msg.includes(":first-child") || msg.includes("pseudo class")) {
      return;
    }
    originalError.apply(console, args as []);
  };

  console.warn = function (...args: unknown[]) {
    const msg = args[0]?.toString() || "";
    if (
      msg.includes(":first-child") ||
      msg.includes("pseudo class") ||
      msg.includes("potentially unsafe")
    ) {
      return;
    }
    originalWarn.apply(console, args as []);
  };
}

void initializeConsoleHost().then(async () => {
  // Warm only the user's selected chat surface after host routing is ready.
  void Promise.all([
    import("./features/conversation-host/versionChoice"),
    import("./utils/navigationMode"),
  ])
    .then(([{ readConversationVersion }, { stripRouterBasename }]) => {
      const pathname = stripRouterBasename(window.location.pathname);
      if (
        readConversationVersion() === "next" &&
        (pathname === "/chat" || pathname.startsWith("/chat/"))
      ) {
        void import("./pages/ChatNext/index").catch(() => undefined);
        void import("./pages/ChatNext/ActiveConversation").catch(
          () => undefined,
        );
      }
    })
    .catch(() => undefined);
  // Begin detection after host/API configuration is established, alongside
  // the application import rather than after the full UI graph has loaded.
  const initialBackendInfo = import("./auth/gate").then(
    ({ resolveBackendInfo }) => resolveBackendInfo(),
  );
  // App owns the error/retry UI; avoid an unhandled rejection while it loads.
  void initialBackendInfo.catch(() => undefined);
  const [{ default: App }, { ThemeProvider }, { i18nReady }] =
    await Promise.all([
      import("./ConsoleApp"),
      import("./contexts/ThemeContext"),
      import("./i18n"),
    ]);
  await Promise.race([
    i18nReady.catch((error: unknown) =>
      console.error("Failed to initialize translations:", error),
    ),
    new Promise<void>((resolve) =>
      window.setTimeout(resolve, INITIAL_RENDER_TIMEOUT_MS),
    ),
  ]);
  createRoot(document.getElementById("root")!).render(
    <ThemeProvider>
      <App initialBackendInfo={initialBackendInfo} />
    </ThemeProvider>,
  );
});
