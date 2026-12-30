"use client";

import { useEffect, useRef } from "react";
import { useSearchParams } from "next/navigation";
import Docs from "@/views/Docs";
import { trackPageView } from "@/lib/analytics";

/**
 * Client wrapper that reads `?q=` and feeds it to the shared Docs component.
 * Kept separate so the `/docs/[slug]` routes never touch `useSearchParams`
 * (which would bail them out of static rendering).
 */
export function DocsSearchClient() {
  const searchParams = useSearchParams();
  const q = searchParams?.get("q") ?? "";
  const reportedQuery = useRef(q);

  // Searching again only changes the query string, and the global route tracker
  // reports on path changes, so consecutive searches from this page would never
  // be counted. The first query is skipped — the tracker already reported it.
  useEffect(() => {
    if (reportedQuery.current === q) return;
    reportedQuery.current = q;
    trackPageView(`/docs/search/${window.location.search}`);
  }, [q]);

  return <Docs slug="search" searchQuery={q} />;
}
