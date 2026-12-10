function decodeFilename(value: string): string {
  try {
    return decodeURIComponent(value);
  } catch {
    return value;
  }
}

export function mediaFilenameFromUrl(
  url: string,
  fallbackFilename: string,
): string {
  if (url.startsWith("data:") || url.startsWith("blob:")) {
    return fallbackFilename;
  }
  const path = url.split(/[?#]/, 1)[0].replace(/\\/g, "/");
  const filename = path.split("/").pop();
  if (!filename) return fallbackFilename;
  const decoded = decodeFilename(filename);
  // A native Windows upload can occupy one encoded URL segment.
  if (/^(?:[a-z]:\\|\\\\)/i.test(decoded))
    return decoded.split("\\").pop() || fallbackFilename;
  return decoded;
}
