import { useEffect } from "react";
import { usePathname } from "next/navigation";
import { trackPageView } from "@/lib/analytics";

/**
 * Reset window scroll on route change and report a GA page view. This is the
 * only place page views are reported from; blog articles add a `blog_view`
 * event on top.
 * Deliberately avoids `useSearchParams` — reading it here (in the root layout)
 * would bail the whole app out of static rendering. Query/hash are read from
 * `window` inside effects instead, which is client-only anyway.
 */
export function ScrollToTop() {
  const pathname = usePathname() ?? "";

  useEffect(() => {
    if (typeof window !== "undefined" && window.location.hash) return;
    window.scrollTo(0, 0);
  }, [pathname]);

  useEffect(() => {
    const query = typeof window !== "undefined" ? window.location.search : "";
    trackPageView(`${pathname}${query}`);
  }, [pathname]);

  return null;
}
