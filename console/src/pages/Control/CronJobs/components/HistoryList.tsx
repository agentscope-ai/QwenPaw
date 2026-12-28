import { useId, useRef, useState, useLayoutEffect } from "react";
import dayjs from "dayjs";
import { useTranslation } from "react-i18next";
import type { CronJobExecutionRecord } from "@/api/types";
import { copyText } from "@/utils/clipboard";
import styles from "../index.module.less";

const statusKeys = new Map([
  ["success", "historyStatusSuccess"],
  ["error", "historyStatusFailed"],
  ["failed", "historyStatusFailed"],
  ["cancelled", "historyStatusCancelled"],
  ["running", "historyStatusRunning"],
  ["skipped", "surfaces.skipped"],
]);

function Detail({ error }: { error: string }) {
  const { t } = useTranslation();
  const id = useId();
  const ref = useRef<HTMLDivElement>(null);
  const [expanded, setExpanded] = useState(false);
  const [overflow, setOverflow] = useState(false);
  const [notice, setNotice] = useState("");
  useLayoutEffect(() => {
    const node = ref.current;
    if (!node || expanded) return;
    const measure = () =>
      setOverflow(node.scrollHeight > node.clientHeight + 1);
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(node);
    return () => observer.disconnect();
  }, [expanded, error]);
  const copy = async () => {
    try {
      await copyText(error);
      setNotice(t("common.copied"));
    } catch {
      if (!ref.current) return;
      setExpanded(true);
      setNotice(t("cronJobs.surfaces.select"));
      const range = document.createRange();
      range.selectNodeContents(ref.current);
      const selection = window.getSelection();
      selection?.removeAllRanges();
      selection?.addRange(range);
    }
  };
  return (
    <div className={styles.detail}>
      <div ref={ref} id={id} className={expanded ? undefined : styles.cut}>
        {error}
      </div>
      <div className={styles.detailActions}>
        {(overflow || error.length > 100 || error.split("\n").length > 2) && (
          <button
            type="button"
            aria-controls={id}
            aria-expanded={expanded}
            onClick={() => setExpanded(!expanded)}
          >
            {t(
              expanded ? "cronJobs.historyCollapse" : "cronJobs.historyExpand",
            )}
          </button>
        )}
        <span role="status">{notice}</span>
        <button type="button" onClick={copy}>
          {t("common.copy")}
        </button>
      </div>
    </div>
  );
}

export function HistoryList({
  records,
  zone,
}: {
  records: CronJobExecutionRecord[];
  zone: string;
}) {
  const { t, i18n } = useTranslation();
  const sorted = records
    .map((item, index) => ({ item, index, time: dayjs(item.run_at).tz(zone) }))
    .sort((a, b) => b.time.valueOf() - a.time.valueOf());
  const date = new Intl.DateTimeFormat(i18n.language, {
    year: "numeric",
    month: "short",
    day: "numeric",
    weekday: "short",
    timeZone: zone,
  });
  return (
    <>
      {sorted.map(({ item, index, time }, i) => {
        const status = String(item.status),
          trigger = String(item.trigger ?? "scheduled"),
          key = statusKeys.get(status);
        const unknown = (value: string) =>
          t("cronJobs.surfaces.unknown") + " · " + value;
        return (
          <section key={item.run_at + "-" + index}>
            {(!i ||
              time.format("YYYY-MM-DD") !==
                sorted[i - 1].time.format("YYYY-MM-DD")) && (
              <h3>
                {time.isValid()
                  ? date.format(time.toDate())
                  : t("cronJobs.surfaces.unknown")}
              </h3>
            )}
            <div className={styles.historyLine}>
              <time>{time.isValid() ? time.format("HH:mm:ss") : "—"}</time>
              <span>
                {trigger === "manual"
                  ? t("cronJobs.historyTriggerManual")
                  : trigger === "scheduled"
                  ? t("cronJobs.historyTriggerScheduled")
                  : unknown(trigger)}
              </span>
              <strong data-status={status}>
                {key ? t("cronJobs." + key) : unknown(status)}
              </strong>
            </div>
            {item.error && <Detail error={item.error} />}
          </section>
        );
      })}
    </>
  );
}
