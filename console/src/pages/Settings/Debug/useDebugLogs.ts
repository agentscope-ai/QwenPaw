import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";

import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";
import {
  debugApi,
  type BackendDebugLogsResponse,
} from "../../../api/modules/debug";

const BACKEND_LOG_LINES = 200;
const BACKEND_REFRESH_MS = 3000;

export type BackendLevelFilter = "all" | "debug" | "info" | "warning" | "error";

export function backendLevelColor(level: BackendLevelFilter): string {
  if (level === "error") return "red";
  if (level === "warning") return "gold";
  if (level === "info") return "blue";
  if (level === "debug") return "geekblue";
  return "default";
}

// API errors may include raw response bodies or private paths.
function readFailure(error: unknown, t: TFunction): string {
  const status =
    error instanceof Error && "status" in error ? error.status : undefined;
  const reason = error instanceof Error ? error.message.split(" - ", 1)[0] : "";
  if (status === 401 || status === 403)
    return t("debug.denied", "Access denied.");
  if (
    status === 408 ||
    status === 504 ||
    /(?:^|[^a-z])(?:timeout|timed out)(?:$|[^a-z])|超时/i.test(reason)
  )
    return t("debug.timeout", "Read timed out.");
  if (/^(offline|failed to fetch|network error)$/i.test(reason))
    return t("debug.offline", "Network unavailable.");
  const fallback = t("debug.backend.loadFailed", "Failed to load backend logs");
  return typeof status === "number" &&
    Number.isInteger(status) &&
    status >= 400 &&
    status < 600
    ? `${fallback} (HTTP ${status})`
    : fallback;
}
export function useDebugLogs() {
  const { t } = useTranslation();
  const fetching = useRef(false);
  const [refreshing, setRefreshing] = useState(false);
  const [refreshed, setRefreshed] = useState(false);
  const refreshTimer = useRef<number>();
  useEffect(() => () => window.clearTimeout(refreshTimer.current), []);

  const [backendLogs, setBackendLogs] =
    useState<BackendDebugLogsResponse | null>(null);
  const [initialLoading, setInitialLoading] = useState(true);
  const firstFetchDone = useRef(false);
  const [backendError, setBackendError] = useState("");
  const [autoRefresh, setAutoRefresh] = useState(true);
  const [backendNewestFirst, setBackendNewestFirst] = useState(true);
  const [backendLevel, setBackendLevel] = useState<BackendLevelFilter>("all");
  const [backendQuery, setBackendQuery] = useState("");

  // ── Fetch backend logs ──────────────────────────────────────────────────

  const loadBackendLogs = useCallback(
    async (manual = false) => {
      if (fetching.current) return;
      fetching.current = true;
      setRefreshing(true);
      const isFirstFetch = !firstFetchDone.current;
      try {
        const res = await debugApi.getBackendLogs(BACKEND_LOG_LINES);
        setBackendLogs(res);
        setBackendError("");
        if (manual) {
          window.clearTimeout(refreshTimer.current);
          setRefreshed(true);
          refreshTimer.current = window.setTimeout(
            () => setRefreshed(false),
            2600,
          );
        }
      } catch (error) {
        setBackendError(readFailure(error, t));
        setRefreshed(false);
      } finally {
        fetching.current = false;
        setRefreshing(false);
        if (isFirstFetch) {
          firstFetchDone.current = true;
          setInitialLoading(false);
        }
      }
    },
    [t],
  );

  // ── Initial load ────────────────────────────────────────────────────────

  useEffect(() => {
    void loadBackendLogs();
  }, [loadBackendLogs]);

  // ── Auto-refresh polling ────────────────────────────────────────────────

  useEffect(() => {
    if (!autoRefresh) return;
    let cancelled = false;
    let timeoutId: number | undefined;

    const tick = async () => {
      if (cancelled) return;
      await loadBackendLogs();
      if (cancelled) return;
      timeoutId = window.setTimeout(() => {
        void tick();
      }, BACKEND_REFRESH_MS);
    };

    timeoutId = window.setTimeout(() => {
      void tick();
    }, BACKEND_REFRESH_MS);
    return () => {
      cancelled = true;
      if (timeoutId !== undefined) {
        window.clearTimeout(timeoutId);
      }
    };
  }, [autoRefresh, loadBackendLogs]);

  // ── Filter and sort ─────────────────────────────────────────────────────

  const backendLines = useMemo(() => {
    const raw = backendLogs?.content || "";
    if (!raw.trim()) return [] as string[];
    const lines = raw.split("\n");
    return backendNewestFirst ? [...lines].reverse() : lines;
  }, [backendLogs?.content, backendNewestFirst]);

  const filteredBackendLines = useMemo(() => {
    const q = backendQuery.trim().toLowerCase();
    return backendLines.filter((line) => {
      if (backendLevel !== "all") {
        const lvl = backendLevel.toUpperCase();
        const levelHit =
          line.includes(` ${lvl} `) ||
          line.includes(`| ${lvl} `) ||
          line.includes(`${lvl} `);
        if (!levelHit) return false;
      }
      if (!q) return true;
      return line.toLowerCase().includes(q);
    });
  }, [backendLines, backendLevel, backendQuery]);

  const copyScope = useRef(0);
  const writing = useRef(false);
  const [copying, setCopying] = useState(false);
  const [copyError, setCopyError] = useState(false);
  const [copiedLines, setCopiedLines] = useState(0);
  const invalidateCopy = useCallback(() => {
    copyScope.current++;
    setCopiedLines(0);
    setCopyError(false);
  }, []);
  useLayoutEffect(invalidateCopy, [
    backendLevel,
    backendQuery,
    backendNewestFirst,
    invalidateCopy,
  ]);
  useEffect(() => {
    if (!copiedLines) return;
    const timer = window.setTimeout(() => setCopiedLines(0), 2600);
    return () => window.clearTimeout(timer);
  }, [copiedLines]);
  // Copy the reading snapshot even if polling has already advanced.
  const handleCopyBackend = async (text = filteredBackendLines.join("\n")) => {
    if (writing.current || !text) return;
    const scope = copyScope.current;
    writing.current = true;
    setCopying(true);
    setCopyError(false);
    setCopiedLines(0);
    try {
      await navigator.clipboard.writeText(text);
      if (scope === copyScope.current) setCopiedLines(text.split("\n").length);
    } catch {
      if (scope === copyScope.current) setCopyError(true);
    } finally {
      writing.current = false;
      setCopying(false);
    }
  };
  return {
    refreshing,
    refreshed,
    copying,
    copyError,
    copiedLines,
    invalidateCopy,
    backendLogs,
    initialLoading,
    backendError,
    autoRefresh,
    setAutoRefresh,
    backendNewestFirst,
    setBackendNewestFirst,
    backendLevel,
    setBackendLevel,
    backendQuery,
    setBackendQuery,
    filteredBackendLines,
    loadBackendLogs,
    handleCopyBackend,
  };
}
