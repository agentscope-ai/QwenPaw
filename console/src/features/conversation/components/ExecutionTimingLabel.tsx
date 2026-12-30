import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { hasDuration, type ExecutionTiming } from "../domain/timing";

/** Refresh the duration label without rerendering message content. */
export function ExecutionTimingLabel({
  timing,
  showSource = true,
}: {
  timing?: ExecutionTiming;
  showSource?: boolean;
}) {
  const { t } = useTranslation();
  const start =
    hasDuration(timing) &&
    timing.source === "local-observation" &&
    Number.isFinite(timing.observingSinceMs)
      ? timing.observingSinceMs
      : undefined;
  const [now, setNow] = useState(() => performance.now());
  useEffect(() => {
    if (start === undefined) return;
    setNow(performance.now());
    const timer = setInterval(() => setNow(performance.now()), 250);
    return () => clearInterval(timer);
  }, [start]);
  if (!hasDuration(timing)) return null;
  const duration =
    timing.durationMs + (start === undefined ? 0 : Math.max(0, now - start));
  return (
    <span
      title={
        timing.source === "server"
          ? t("chat.executionTiming.server", "服务端耗时")
          : t("chat.executionTiming.local", "本次连接观察耗时")
      }
    >
      {showSource && timing.source === "local-observation"
        ? start === undefined
          ? `${t("chat.executionTiming.observed", "已观察")} `
          : `${t("chat.executionTiming.observing", "观察中")} `
        : ""}
      {duration < 60_000
        ? `${(duration / 1000).toFixed(1)} s`
        : t("chat.executionTiming.minutesSeconds", {
            defaultValue: "{{minutes}}分 {{seconds}}秒",
            minutes: Math.floor(duration / 60_000),
            seconds: Math.floor((duration % 60_000) / 1000),
          })}
    </span>
  );
}
