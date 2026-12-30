/**
 * Single source of truth for the site base path.
 *
 * Previously provided by Vite's `import.meta.env.BASE_URL`. next.config.mjs now
 * derives it from `NEXT_PUBLIC_BASE_PATH` (or the legacy `VITE_BASE_PATH`), sets
 * Next's `basePath` from the same value and inlines it here, so hand-written
 * asset/URL prefixes (e.g. `${BASE_URL}agentscope.svg`) keep working when the
 * export is served from a subdirectory. Always ends with a slash; "/" when the
 * site is served from the domain root.
 */
const configured = process.env.NEXT_PUBLIC_BASE_PATH || "/";

export const BASE_URL = configured.endsWith("/")
  ? configured
  : `${configured}/`;
