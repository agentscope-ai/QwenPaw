import { getRuntimeBasePath } from "./runtimeBasePath";

/** Raw paths may contain literal delimiters. Only file URIs have a query or fragment. */
export function filePreviewPath(value: string): string {
  if (!value.startsWith("file://")) return value;
  // Split before decoding so escaped delimiters remain filename characters.
  const path = value.slice("file://".length).split(/[?#]/, 1)[0];
  try {
    return decodeURIComponent(path);
  } catch {
    // Older file URLs can contain literal, unescaped percent signs.
    return path;
  }
}

/** Keep the file path encoded until the caller applies its platform rules. */
export function encodedPreviewPath(url: string): string {
  const marker = "/files/preview/";
  let path = url.split(/[?#]/, 1)[0].replace(/^https?:\/\/[^/]+/i, "");
  const mount = getRuntimeBasePath();
  if (mount) {
    // Both the mount and the filename can contain the preview route. Compare
    // only the mount segments, since a browser may have escaped them already.
    const prefix = path.split("/", mount.split("/").length).join("/");
    try {
      if (decodeURIComponent(prefix) === mount)
        path = path.slice(prefix.length);
    } catch {
      // A malformed escape cannot represent the runtime mount.
    }
  }
  const index = path.indexOf(marker);
  return index < 0 ? "" : path.slice(index + marker.length);
}
