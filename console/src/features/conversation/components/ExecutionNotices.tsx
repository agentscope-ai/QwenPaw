import { useTranslation } from "react-i18next";
import {
  parseModelFallbackEvents,
  modelFallbackEventKey,
  parseMediaOmittedNotice,
} from "../../../pages/Chat/fallbackNotice";

/** Read-only metadata; no synthetic messages or execution commands. */
export function ExecutionNotices({
  payload,
}: {
  payload:
    | { metadata?: unknown; status?: unknown; error?: unknown }
    | undefined;
}) {
  const { t } = useTranslation();
  if (!payload) return null;
  const events = [
    ...new Map(
      parseModelFallbackEvents(payload).map((event) => [
        modelFallbackEventKey(event),
        event,
      ]),
    ).entries(),
  ];
  const omitted = parseMediaOmittedNotice(payload);
  const error =
    payload.status === "failed" &&
    payload.error &&
    typeof payload.error === "object" &&
    !Array.isArray(payload.error)
      ? (payload.error as Record<string, unknown>)
      : undefined;
  const errorText = [error?.code, error?.message]
    .filter(
      (value): value is string => typeof value === "string" && !!value.trim(),
    )
    .join(": ");
  if (!events.length && !omitted && !errorText) return null;
  return (
    <aside aria-label={t("chat.executionNotices", "执行提示")}>
      {errorText && <p role="alert">{errorText}</p>}
      {events.map(([key, event]) => (
        <p key={key}>
          {t("chat.modelFallbackNotice", {
            from: [event.from_provider_id, event.from_model_id]
              .filter(Boolean)
              .join(":"),
            to: [event.to_provider_id, event.to_model_id]
              .filter(Boolean)
              .join(":"),
            reason: event.reason_kind || "unknown",
            defaultValue: "模型已从 {{from}} 回退到 {{to}}（{{reason}}）。",
          })}
        </p>
      ))}
      {omitted && (
        <p>
          {t("chat.mediaOmittedNotice", {
            count: omitted.count,
            reason: omitted.reason ? ` (${omitted.reason})` : "",
            defaultValue:
              "本次请求有 {{count}} 个媒体附件未发送给模型。{{reason}}",
          })}
        </p>
      )}
    </aside>
  );
}
