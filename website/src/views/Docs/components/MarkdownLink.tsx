import type { ReactNode } from "react";
import { Link } from "@/components/Link";

interface MarkdownLinkProps {
  href?: string;
  children?: ReactNode;
}

/**
 * Renders a link found in doc/FAQ markdown.
 *
 * Doc-relative targets (`./cli#anchor`, `/docs/cli`) become client-side routes;
 * everything else opens in a new tab. Shared by the doc body and the FAQ
 * answers — the FAQ lives at `/docs/faq/`, so a relative `./cli` left to the
 * browser would resolve to `/docs/faq/cli` and 404.
 */
export function MarkdownLink({ href, children }: MarkdownLinkProps) {
  const trimmed = href?.replace(/\.md$/, "") ?? "";
  const isRelative = trimmed.startsWith("./") || trimmed.startsWith("/docs/");

  if (isRelative) {
    const path = trimmed.startsWith("./")
      ? "/docs/" + trimmed.slice(2)
      : trimmed;
    const [pathname, hash] = path.split("#");
    const to = hash ? `${pathname}#${hash}` : pathname;
    return <Link to={to}>{children}</Link>;
  }

  return (
    <a href={href} target="_blank" rel="noopener noreferrer">
      {children}
    </a>
  );
}
