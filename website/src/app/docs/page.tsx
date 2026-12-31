import type { Metadata } from "next";
import { RedirectTo } from "@/components/RedirectTo";
import { getDocTitle } from "@/lib/content";
import { buildPageMetadata } from "@/lib/metadata";

// The page only redirects to the intro, so its share metadata describes the
// destination: the nav links here and visitors copy this URL.
export const metadata: Metadata = buildPageMetadata({
  title: "Documentation",
  description: `${
    getDocTitle("intro") || "Documentation"
  } — QwenPaw documentation.`,
  path: "/docs/intro/",
});

export default function DocsIndexPage() {
  return <RedirectTo to="/docs/intro/" />;
}
