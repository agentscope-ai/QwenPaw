"use client";

import { usePathname } from "next/navigation";
import { Footer } from "@/components/Footer";

/**
 * Route prefixes that ship their own full-height app shell (sticky sidebar)
 * and therefore omit the global site footer. Everything else gets the footer.
 */
const FOOTERLESS_PREFIXES = ["/docs", "/evaluation", "/release-notes"];

export function SiteFooter() {
  const pathname = usePathname() ?? "/";
  // Normalize trailing slashes so `/docs/intro/` and `/docs/intro` both match.
  const normalized = pathname.replace(/\/+$/, "") || "/";
  const hideFooter = FOOTERLESS_PREFIXES.some(
    (prefix) =>
      normalized === prefix || normalized.startsWith(`${prefix}/`),
  );
  if (hideFooter) {
    return null;
  }
  return <Footer />;
}
