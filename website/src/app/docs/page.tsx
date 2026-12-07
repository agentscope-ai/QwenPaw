import type { Metadata } from "next";
import { RedirectTo } from "@/components/RedirectTo";
import { absoluteUrl } from "@/lib/site";

export const metadata: Metadata = {
  title: "Documentation",
  // Canonical points at the real intro page to avoid duplicate content.
  alternates: { canonical: absoluteUrl("/docs/intro/") },
};

export default function DocsIndexPage() {
  return <RedirectTo to="/docs/intro/" />;
}
