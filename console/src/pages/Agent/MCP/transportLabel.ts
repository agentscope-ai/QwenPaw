export function transportLabel(value?: string) {
  switch (value) {
    case "stdio":
      return "Stdio";
    case "sse":
      return "SSE";
    case "streamable_http":
      return "Streamable HTTP";
    default:
      return value;
  }
}
