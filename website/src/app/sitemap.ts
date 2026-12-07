import type { MetadataRoute } from "next";
import { getAllBlogSlugs, getAllDocSlugs } from "@/lib/content";
import { SITE_URL } from "@/lib/site";

// Required for metadata routes under `output: export`.
export const dynamic = "force-static";

/**
 * Static sitemap. Only the prerendered English URLs are listed (the canonical,
 * crawlable version); zh is a client-side switch and is not indexed.
 */
export default function sitemap(): MetadataRoute.Sitemap {
  const lastModified = new Date();

  const staticPages: Array<{ path: string; priority: number }> = [
    { path: "/", priority: 1.0 },
    { path: "/downloads/", priority: 0.7 },
    { path: "/blog/", priority: 0.8 },
    { path: "/evaluation/", priority: 0.7 },
    { path: "/evaluation/benchmarks/", priority: 0.5 },
    { path: "/release-notes/", priority: 0.6 },
    { path: "/usage-policy/", priority: 0.3 },
  ];

  const entries: MetadataRoute.Sitemap = staticPages.map(
    ({ path, priority }) => ({
      url: `${SITE_URL}${path}`,
      lastModified,
      changeFrequency: "weekly",
      priority,
    }),
  );

  for (const slug of getAllDocSlugs()) {
    entries.push({
      url: `${SITE_URL}/docs/${slug}/`,
      lastModified,
      changeFrequency: "weekly",
      priority: 0.6,
    });
  }

  for (const slug of getAllBlogSlugs()) {
    entries.push({
      url: `${SITE_URL}/blog/${slug}/`,
      lastModified,
      changeFrequency: "monthly",
      priority: 0.7,
    });
  }

  return entries;
}
