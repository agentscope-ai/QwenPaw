export function controlActionErrorMessage(
  err: unknown,
  t: (key: string, fallback: string) => string,
): string {
  const msg = err instanceof Error ? err.message : String(err ?? "");
  if (/\b404\b/.test(msg) || /not found/i.test(msg)) {
    return t(
      "tool.control.toast.notFound",
      "Tool call not found (it may have already finished).",
    );
  }
  if (/\b409\b|cannot offload|cannot cancel|cannot extend/i.test(msg)) {
    return t(
      "tool.control.toast.conflict",
      "Action rejected (tool state changed or limit reached).",
    );
  }
  if (/failed to fetch|networkerror|network request failed/i.test(msg)) {
    return t(
      "tool.control.toast.networkError",
      "Network error. Check your connection and try again.",
    );
  }
  return t(
    "tool.control.toast.actionFailed",
    "Action failed. The tool may have finished or the request was rejected.",
  );
}
