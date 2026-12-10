import { chatApi } from "@/api/modules/chat";

/** Decode each path segment; keeps `/` delimiters (including repeated `/`). */
function decodeUriPathSegments(path: string): string {
  return path
    .split("/")
    .map((segment) => {
      if (!segment) return segment;
      try {
        return decodeURIComponent(segment);
      } catch {
        return segment;
      }
    })
    .join("/");
}

/** Convert file URL to stored path for backend: keep full path after `/files/preview/`. */
export function toStoredName(v: string): string {
  const marker = "/files/preview/";
  const idx = v.indexOf(marker);
  if (idx !== -1) {
    let rest = v.slice(idx + marker.length);
    const q = rest.indexOf("?");
    if (q !== -1) rest = rest.slice(0, q);
    const h = rest.indexOf("#");
    if (h !== -1) rest = rest.slice(0, h);
    if (rest) {
      const decoded = decodeUriPathSegments(rest);
      // UNC paths (including verbatim paths) already have a root.
      const isWindowsAbsolute =
        /^[a-zA-Z]:[\\/]/.test(decoded) || decoded.startsWith("\\\\");
      if (isWindowsAbsolute) return decoded;
      return decoded.startsWith("/") ? decoded : `/${decoded}`;
    }
  }
  return v;
}

/** Build the preview URL from either a stored path or a file URI. */
export function toDisplayUrl(url?: string): string {
  if (!url || /^(https?:|data:)/.test(url)) return url || "";
  if (url.startsWith("file://")) {
    try {
      const file = new URL(url);
      url = decodeUriPathSegments(
        file.host ? `//${file.host}${file.pathname}` : file.pathname,
      );
    } catch {
      // Some older messages contain a raw path following file://.
      url = decodeUriPathSegments(url.slice("file://".length));
    }
  }
  return chatApi.filePreviewUrl(url.startsWith("/") ? url : `/${url}`);
}
