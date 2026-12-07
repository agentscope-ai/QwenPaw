"use client";

import { useSearchParams } from "next/navigation";
import Docs from "@/views/Docs";

/**
 * Client wrapper that reads `?q=` and feeds it to the shared Docs component.
 * Kept separate so the `/docs/[slug]` routes never touch `useSearchParams`
 * (which would bail them out of static rendering).
 */
export function DocsSearchClient() {
  const searchParams = useSearchParams();
  const q = searchParams?.get("q") ?? "";
  return <Docs slug="search" searchQuery={q} />;
}
