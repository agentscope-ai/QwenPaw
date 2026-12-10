import type { Metadata } from "next";
import Blog from "@/views/Blog";
import { getBlogList } from "@/lib/content";
import { buildPageMetadata } from "@/lib/metadata";

export const metadata: Metadata = buildPageMetadata({
  title: "Blog",
  description:
    "QwenPaw engineering blog: product updates, architecture deep-dives and hands-on guides.",
  path: "/blog/",
});

export default function BlogPage() {
  // English list is read at build time and baked into the exported HTML.
  const initialPosts = getBlogList("en");
  return <Blog initialPosts={initialPosts} />;
}
