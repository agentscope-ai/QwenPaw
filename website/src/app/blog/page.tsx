import type { Metadata } from "next";
import Blog from "@/views/Blog";
import { getBlogList } from "@/lib/content";
import { absoluteUrl } from "@/lib/site";

export const metadata: Metadata = {
  title: "Blog",
  description:
    "QwenPaw engineering blog: product updates, architecture deep-dives and hands-on guides.",
  alternates: {
    canonical: absoluteUrl("/blog/"),
    languages: {
      en: absoluteUrl("/blog/"),
      "x-default": absoluteUrl("/blog/"),
    },
  },
};

export default function BlogPage() {
  // English list is read at build time and baked into the exported HTML.
  const initialPosts = getBlogList("en");
  return <Blog initialPosts={initialPosts} />;
}
