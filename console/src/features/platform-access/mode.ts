import { isPlatformWebApp } from "../platform-web/client";

export function hostedPlatformOrigin(origin: string): string | null {
  const match =
    /^https:\/\/[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.qwenpaw\.(platform(?:-pre)?\.agentscope\.io)$/.exec(
      origin,
    );
  return match ? `https://${match[1]}` : null;
}

// An isolated Web App frame can share the hosted deployment suffix.
export const hostedOrigin = isPlatformWebApp
  ? null
  : hostedPlatformOrigin(window.location.origin);
export const accessMode = isPlatformWebApp
  ? "platform-web"
  : hostedOrigin
  ? "hosted"
  : "local";
