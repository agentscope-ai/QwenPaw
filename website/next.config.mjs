import { dirname } from "node:path";
import { fileURLToPath } from "node:url";

const currentDir = dirname(fileURLToPath(import.meta.url));

/** @type {import('next').NextConfig} */
const nextConfig = {
  output: "export",
  trailingSlash: true,
  reactStrictMode: true,
  images: {
    unoptimized: true,
  },
  // Pin the workspace root so Turbopack doesn't walk up past the git repo
  // looking for a lockfile (silences the ignored-lockfile warning).
  turbopack: {
    root: currentDir,
  },
};

export default nextConfig;
