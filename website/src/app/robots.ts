import type { MetadataRoute } from "next";
import { SITE_URL } from "@/lib/site";

// Required for metadata routes under `output: export`.
export const dynamic = "force-static";

export default function robots(): MetadataRoute.Robots {
  return {
    rules: {
      userAgent: "*",
      allow: "/",
      // Query-driven search results carry no indexable content.
      disallow: ["/docs/search"],
    },
    sitemap: `${SITE_URL}/sitemap.xml`,
  };
}
