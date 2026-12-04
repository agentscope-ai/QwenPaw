import { useCallback, useEffect, useMemo, useRef, useState } from "react";

/**
 * Same-origin official qwenpaw-data-console embed bundle, refreshed by scripts/update-data-console.sh. The build uses
 * hash routing, so tab switches navigate the live iframe without reloading
 * it — chat runs keep streaming while other pages are visible.
 */
const CONSOLE_PATH =
  "/api/frontend_plugin/qwenpaw-data/files/ui/dist/data-console/index.html";

type PawHost = {
  apiBaseUrl?: string;
  getApiToken?: () => string | null;
  getSelectedAgentId?: () => string;
};

function hostApi(): PawHost | undefined {
  return (window as unknown as { QwenPaw?: { host?: PawHost } }).QwenPaw?.host;
}

function consoleIndexUrl(apiBaseUrl?: string): string {
  const base = apiBaseUrl?.replace(/\/$/, "");
  return base ? `${base}${CONSOLE_PATH}` : CONSOLE_PATH;
}

function handoffId(): string {
  const bytes = new Uint8Array(16);
  window.crypto.getRandomValues(bytes);
  return Array.from(bytes, (value) => value.toString(16).padStart(2, "0")).join(
    "",
  );
}

type Availability = "checking" | "ready" | "missing";

export function EmbeddedDataConsole({
  route,
  active,
}: {
  route: string;
  active: boolean;
}) {
  const iframeRef = useRef<HTMLIFrameElement>(null);
  const initialRouteRef = useRef(route);
  const bridgeNonce = useMemo(handoffId, []);
  const [apiBaseUrl, setApiBaseUrl] = useState(
    () => hostApi()?.apiBaseUrl || "",
  );
  const frameUrl = useMemo(() => {
    const url = new URL(consoleIndexUrl(apiBaseUrl), window.location.href);
    url.searchParams.set("paw_handoff", bridgeNonce);
    url.hash = initialRouteRef.current;
    return url.toString();
  }, [apiBaseUrl, bridgeNonce]);
  const [availability, setAvailability] = useState<Availability>("checking");
  const [loaded, setLoaded] = useState(false);

  useEffect(() => {
    const refresh = () => {
      const next = hostApi()?.apiBaseUrl || "";
      setApiBaseUrl((current) => (current === next ? current : next));
    };
    const timer = window.setInterval(refresh, 500);
    return () => window.clearInterval(timer);
  }, []);

  const sendHostContext = useCallback(() => {
    const frame = iframeRef.current?.contentWindow;
    if (!frame) return;
    const host = hostApi();
    try {
      frame.postMessage(
        {
          type: "qwenpaw-data-host-context",
          nonce: bridgeNonce,
          workspace_id: host?.getSelectedAgentId?.() || "default",
          token: host?.getApiToken?.() || "",
        },
        new URL(frameUrl).origin,
      );
    } catch {
      // The embedded bridge is optional in standalone preview builds.
    }
  }, [bridgeNonce, frameUrl]);

  useEffect(() => {
    let cancelled = false;
    const token = hostApi()?.getApiToken?.();
    const headers = token ? { Authorization: `Bearer ${token}` } : undefined;
    fetch(frameUrl, { method: "GET", cache: "no-cache", headers })
      .then((response) => {
        if (!cancelled) setAvailability(response.ok ? "ready" : "missing");
      })
      .catch(() => {
        if (!cancelled) setAvailability("missing");
      });
    return () => {
      cancelled = true;
    };
  }, [frameUrl]);

  useEffect(() => {
    if (!loaded) return;
    sendHostContext();
    const timer = window.setInterval(sendHostContext, 1000);
    return () => window.clearInterval(timer);
  }, [loaded, sendHostContext]);

  useEffect(() => {
    if (!loaded) return;
    const frame = iframeRef.current;
    if (!frame?.contentWindow) return;
    try {
      // Reading a cross-origin frame's location is forbidden, but fragment
      // navigation is a safe, reload-free operation for both browser and WebView.
      frame.contentWindow.location.hash = route;
    } catch {
      const url = new URL(frameUrl);
      url.hash = route;
      frame.src = url.toString();
    }
  }, [route, loaded, frameUrl]);

  if (availability === "missing") {
    return (
      <div className="qwenpaw-data-embedded-console__empty">
        <b>Analysis console installation is incomplete</b>
        <p>
          The embedded Data console is missing from this app package. Reinstall
          QwenPaw-Data or ask the package maintainer for a complete build.
        </p>
      </div>
    );
  }

  return (
    <div className="qwenpaw-data-embedded-console">
      {availability === "checking" || !loaded ? (
        <div
          className="qwenpaw-data-embedded-console__loading"
          aria-hidden={active ? undefined : true}
        >
          Loading console…
        </div>
      ) : null}
      {availability === "ready" ? (
        <iframe
          ref={iframeRef}
          src={frameUrl}
          title="QwenPaw-Data analysis console"
          onLoad={() => setLoaded(true)}
        />
      ) : null}
    </div>
  );
}
