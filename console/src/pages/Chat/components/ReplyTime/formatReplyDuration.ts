/** Format milliseconds as `850ms`, `12.4s` or `2m 05s`. */
export function formatReplyDuration(ms: number): string {
  if (ms < 1000) return `${ms}ms`;
  // Compare the rounded value, so 59 960 ms reads "1m 00s" and not "60.0s".
  const tenths = Math.round(ms / 100);
  if (tenths < 600) return `${(tenths / 10).toFixed(1)}s`;
  const seconds = Math.round(ms / 1000);
  return `${Math.floor(seconds / 60)}m ${String(seconds % 60).padStart(
    2,
    "0",
  )}s`;
}
