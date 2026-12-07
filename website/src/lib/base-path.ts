/**
 * Single source of truth for the site base path.
 *
 * Previously provided by Vite's `import.meta.env.BASE_URL`. The Next.js static
 * export is served from the site root, so this stays "/" and keeps asset/URL
 * prefixes (e.g. `${BASE_URL}agentscope.svg`) working unchanged.
 */
export const BASE_URL = "/";
