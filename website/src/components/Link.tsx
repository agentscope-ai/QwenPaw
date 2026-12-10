import NextLink from "next/link";
import type { ComponentProps } from "react";

type NextLinkProps = ComponentProps<typeof NextLink>;

/**
 * Drop-in replacement for react-router-dom's <Link> that keeps the existing
 * `to` prop while delegating to next/link's `href`. This avoids touching the
 * ~95 `to=` call sites across the codebase during the Next.js migration.
 */
export type LinkProps = Omit<NextLinkProps, "href"> & {
  to: NextLinkProps["href"];
};

export function Link({ to, ...rest }: LinkProps) {
  return <NextLink href={to} {...rest} />;
}
