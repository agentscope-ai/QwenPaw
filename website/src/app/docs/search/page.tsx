import { Suspense } from "react";
import type { Metadata } from "next";
import { DocsSearchClient } from "./client";
import { absoluteUrl } from "@/lib/site";

export const metadata: Metadata = {
  title: "Search",
  // Search results are query-driven and not meant to be indexed.
  robots: { index: false, follow: false },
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
