/** Canonical site identity shared by metadata, sitemap and robots. */
export const SITE_URL = "https://qwenpaw.agentscope.io";
export const SITE_NAME = "QwenPaw";

/** Join an absolute site URL from a path, tolerating trailing slashes. */
export function absoluteUrl(path = "/"): string {
  const p = path.startsWith("/") ? path : `/${path}`;
  return `${SITE_URL}${p}`;
}
