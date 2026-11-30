import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { ApiRequestError } from "../../api/request";
import {
  getAuthenticatedStorageUserId,
  getUserScopedStorageKey,
} from "../../stores/identityStorage";

export function formatKnowledgeDate(value?: string | null, locale?: string) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? "—"
    : new Intl.DateTimeFormat(locale, {
        dateStyle: "medium",
        timeStyle: "short",
      }).format(date);
}

export function isKnowledgeUnavailable(error: unknown) {
  return (
    error instanceof ApiRequestError && [403, 404, 410].includes(error.status)
  );
}

export function useKnowledgeNavigation() {
  const { pathname, search } = useLocation();
  const navigate = useNavigate();
  const update = useCallback(
    (changes: Record<string, string | null>, replace = false) => {
      const params = new URLSearchParams(search);
      for (const [name, value] of Object.entries(changes)) {
        if (value) params.set(name, value);
        else params.delete(name);
      }
      navigate({ pathname, search: params.toString() }, { replace });
    },
    [navigate, pathname, search],
  );
  return { params: new URLSearchParams(search), update };
}

export function useKnowledgeRefresh() {
  const [revision, setRevision] = useState(0);
  const refresh = useCallback(() => setRevision((value) => value + 1), []);
  useEffect(() => {
    const onVisibility = () => {
      if (document.visibilityState === "visible") refresh();
    };
    document.addEventListener("visibilitychange", onVisibility);
    return () => document.removeEventListener("visibilitychange", onVisibility);
  }, [refresh]);
  return [revision, refresh] as const;
}

export function useKnowledgeScroll<T extends HTMLElement>(
  scope: string,
  ready: boolean,
) {
  const scroll = useRef<T | null>(null);
  const userId = getAuthenticatedStorageUserId();
  const key = userId
    ? getUserScopedStorageKey(`knowledge-scroll:${scope}`, userId)
    : null;
  useLayoutEffect(() => {
    const node = scroll.current;
    if (!key || !node || !ready) return;
    try {
      node.scrollTop = Number(sessionStorage.getItem(key)) || 0;
    } catch {
      return;
    }
    const save = () => {
      try {
        sessionStorage.setItem(key, String(node.scrollTop));
      } catch {
        // The catalog remains usable without UI persistence.
      }
    };
    node.addEventListener("scroll", save, { passive: true });
    return () => node.removeEventListener("scroll", save);
  }, [key, ready]);
  return scroll;
}

export function useKnowledgeData<T>(
  key: string | null,
  revision: number,
  load: (signal: AbortSignal) => Promise<T>,
) {
  const [result, setResult] = useState<{
    key: string;
    revision: number;
    data?: T;
    error?: unknown;
  }>();
  useEffect(() => {
    if (key === null) return;
    const controller = new AbortController();
    void load(controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setResult({ key, revision, data });
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) setResult({ key, revision, error });
      });
    return () => controller.abort();
  }, [key, revision, load]);
  return key === result?.key ? result : undefined;
}
