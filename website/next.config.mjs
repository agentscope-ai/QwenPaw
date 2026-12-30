import { dirname } from "node:path";
import { fileURLToPath } from "node:url";

const currentDir = dirname(fileURLToPath(import.meta.url));

/**
 * Directory the export is served from, e.g. "/preview". `VITE_BASE_PATH` is the
 * pre-Next.js name and is still accepted. Read once here so Next's `basePath`
 * and the runtime `BASE_URL` (src/lib/base-path.ts) can never disagree.
 */
const requested = (
  process.env.NEXT_PUBLIC_BASE_PATH ??
  process.env.VITE_BASE_PATH ??
  ""
)
  .trim()
  .replace(/\/+$/, "");
// Next wants a leading slash and no trailing one; "" keeps the site at root.
const basePath = requested
  ? requested.startsWith("/")
    ? requested
    : `/${requested}`
  : "";

/** @type {import('next').NextConfig} */
const nextConfig = {
  output: "export",
  trailingSlash: true,
  reactStrictMode: true,
  images: {
    unoptimized: true,
  },
  ...(basePath ? { basePath } : {}),
  // Inlined into the client bundle: `BASE_URL` prefixes every asset/data URL
  // the app fetches by hand, so it has to carry the same base path.
  env: {
    NEXT_PUBLIC_BASE_PATH: basePath ? `${basePath}/` : "/",
  },
  // Pin the workspace root so Turbopack doesn't walk up past the git repo
  // looking for a lockfile (silences the ignored-lockfile warning).
  turbopack: {
    root: currentDir,
  },
};

export default nextConfig;
