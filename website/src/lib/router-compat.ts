/**
 * Thin adapters that reproduce the react-router-dom hook surface on top of
 * next/navigation. Keeping these here means migrated files only swap their
 * import line instead of rewriting every call site.
 */
import { useCallback, useEffect, useState } from "react";
import {
  useParams as useNextParams,
  usePathname,
  useRouter,
} from "next/navigation";

/** react-router `useParams()` → next/navigation `useParams()`. */
export function useParams<
  T extends Record<string, string> = Record<string, string>,
>(): T {
  return useNextParams() as T;
}

/**
 * Next is configured with `trailingSlash: true`, so pushing a path WITHOUT a
 * trailing slash makes the client-side RSC prefetch request `<path>.txt`, which
 * misses the exported `<path>/index.txt` and 404s. Next then falls back to a
 * full page load, throwing away all client state (e.g. the evaluation weights
 * shared between the leaderboard and a run — see views/Evaluation/viewState.ts).
 * react-router paths never carried the slash, so normalize them here. Query and
 * hash are preserved; absolute URLs are left untouched.
 */
function withTrailingSlash(to: string) {
  if (/^(?:[a-z][a-z0-9+.-]*:)?\/\//i.test(to)) return to;
  const hashAt = to.indexOf("#");
  const hash = hashAt >= 0 ? to.slice(hashAt) : "";
  const rest = hashAt >= 0 ? to.slice(0, hashAt) : to;
  const queryAt = rest.indexOf("?");
  const query = queryAt >= 0 ? rest.slice(queryAt) : "";
  const path = queryAt >= 0 ? rest.slice(0, queryAt) : rest;
  if (!path || path.endsWith("/")) return `${path}${query}${hash}`;
  return `${path}/${query}${hash}`;
}

/** react-router `useNavigate()` → a function backed by next `useRouter()`. */
export function useNavigate() {
  const router = useRouter();
  return useCallback(
    (to: string, opts?: { replace?: boolean }) => {
      const href = withTrailingSlash(to);
      if (opts?.replace) router.replace(href);
      else router.push(href);
    },
    [router],
  );
}

/**
 * react-router `useLocation()` → derived from next `usePathname()` plus the
 * browser's `search`/`hash`.
 *
 * IMPORTANT: this intentionally does NOT use next's `useSearchParams()`. That
 * hook bails a route out of static rendering (the prerendered HTML would only
 * contain the Suspense fallback), which would defeat the SSG goal. `search` and
 * `hash` are read from `window` inside an effect, so they are empty during
 * prerender and populate on the client — consumers only read them in effects.
 */
export function useLocation() {
  const pathname = usePathname();
  const [search, setSearch] = useState("");
  const [hash, setHash] = useState("");

  useEffect(() => {
    const read = () => {
      setSearch(window.location.search);
      setHash(window.location.hash);
    };
    read();
    window.addEventListener("popstate", read);
    window.addEventListener("hashchange", read);
    return () => {
      window.removeEventListener("popstate", read);
      window.removeEventListener("hashchange", read);
    };
  }, [pathname]);

  return { pathname, search, hash };
}
