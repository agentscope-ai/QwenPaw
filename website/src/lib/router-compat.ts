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

/** react-router `useNavigate()` → a function backed by next `useRouter()`. */
export function useNavigate() {
  const router = useRouter();
  return useCallback(
    (to: string, opts?: { replace?: boolean }) => {
      if (opts?.replace) router.replace(to);
      else router.push(to);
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
