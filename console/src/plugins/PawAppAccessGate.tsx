import { useEffect, useState, type ReactNode } from "react";
import { Alert, Button, Spin } from "antd";
import { useTranslation } from "react-i18next";
import { getApiToken } from "../api/config";
import { prepareBrowserSession } from "./pawapp-sdk/browserSession";
import {
  checkPawAppFrontend,
  loadPawApp,
  PawAppStartingError,
} from "./usePluginLoader";

const STARTUP_RETRY_MS = 3_000;
const STARTUP_TIMEOUT_MS = 5 * 60_000;

/** Every navigation path waits for native resource authentication. */
export function PawAppAccessGate({
  appId,
  entryPage,
  children,
}: {
  appId: string;
  entryPage?: string;
  children: ReactNode;
}) {
  const { t } = useTranslation();
  const [ready, setReady] = useState("");
  const [error, setError] = useState<Error | null>(null);
  const [starting, setStarting] = useState(false);
  const [retry, setRetry] = useState(0);
  const [token, setToken] = useState(getApiToken);
  const identity = `${appId}:${token}`;

  useEffect(() => {
    const changed = () => setToken(getApiToken());
    window.addEventListener("storage", changed);
    window.addEventListener("qwenpaw:auth-changed", changed);
    return () => {
      window.removeEventListener("storage", changed);
      window.removeEventListener("qwenpaw:auth-changed", changed);
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    let renewAt: number | null = 0;
    let startupDeadline = 0;
    setReady("");
    setError(null);
    setStarting(false);
    async function prepare() {
      try {
        if (entryPage && renewAt === 0) {
          await checkPawAppFrontend(appId, entryPage);
          if (cancelled) return;
        }
        if (renewAt !== null && Date.now() >= renewAt) {
          const seconds = await prepareBrowserSession(appId);
          renewAt =
            seconds === null
              ? null
              : Date.now() + Math.max(1, seconds - 60) * 1000;
        }
        if (cancelled) return;
        if (entryPage) await loadPawApp(appId, entryPage);
        if (cancelled) return;
        startupDeadline = 0;
        setStarting(false);
        setReady(identity);
        if (renewAt !== null) {
          timer = setTimeout(prepare, Math.max(0, renewAt - Date.now()));
        }
      } catch (cause) {
        if (cancelled) return;
        setReady("");
        if (cause instanceof PawAppStartingError) {
          const now = Date.now();
          startupDeadline ||= now + STARTUP_TIMEOUT_MS;
          if (now < startupDeadline) {
            setStarting(true);
            timer = setTimeout(
              prepare,
              Math.min(STARTUP_RETRY_MS, startupDeadline - now),
            );
            return;
          }
        }
        setStarting(false);
        setError(cause instanceof Error ? cause : new Error(String(cause)));
      }
    }
    void prepare();
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [appId, identity, entryPage, retry]);

  if (error) {
    return (
      <Alert
        type="error"
        message={
          error instanceof PawAppStartingError
            ? t("appCenter.appStartupTimeout")
            : error.message
        }
        action={
          <Button onClick={() => setRetry((value) => value + 1)}>
            {t("common.retry", "Retry")}
          </Button>
        }
      />
    );
  }
  if (starting)
    return <Alert type="info" message={t("appCenter.appStarting")} />;
  if (ready !== identity) return <Spin />;
  return children;
}
