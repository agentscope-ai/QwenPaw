import type { TFunction } from "i18next";
import { parseErrorDetail } from "@/utils/error";
import { pluginErrorMessage } from "@/utils/pluginError";

// request.ts appends the raw response for structured error consumers.
export function whisperError(error: unknown, fallback: string, t: TFunction) {
  const message = pluginErrorMessage(error, fallback, t);
  const detail = parseErrorDetail(new Error(message));
  if (detail) {
    const text =
      typeof detail === "string" ? detail : detail.message ?? detail.error;
    if (typeof text !== "string" || /^\s*[{<[]/.test(text)) return fallback;
    return pluginErrorMessage(text, fallback, t);
  }
  const summary = message.split(/ - (?=\s*[{<[])/, 1)[0];
  if (/^\s*[{<[]/.test(summary)) return fallback;
  const [first] = summary.split(" - ");
  return first && summary === `${first} - ${first}`
    ? first
    : summary || fallback;
}
