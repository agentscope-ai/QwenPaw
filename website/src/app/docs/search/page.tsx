import { Suspense } from "react";
import type { Metadata } from "next";
import { DocsSearchClient } from "./client";
import { absoluteUrl } from "@/lib/site";
import { buildPageMetadata } from "@/lib/metadata";

export const metadata: Metadata = {
  ...buildPageMetadata({
    title: "Search",
    description: "Search the QwenPaw documentation.",
    path: "/docs/search/",
  }),
  // Search results are query-driven and not meant to be indexed.
  robots: { index: false, follow: false },
  // No hreflang alternates on a page that is not indexed.
  alternates: { canonical: absoluteUrl("/docs/search/") },
};

export default function DocsSearchPage() {
  // `useSearchParams` requires a Suspense boundary during static export.
  return (
    <Suspense fallback={null}>
      <DocsSearchClient />
    </Suspense>
  );
}
