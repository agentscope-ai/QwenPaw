import { useCallback, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, Input, Select, Switch, Tag } from "antd";
import { ChevronDown, Copy, RefreshCw, Search } from "lucide-react";
import { PageHeader } from "@/components/PageHeader";
import { useDebugLogs, backendLevelColor } from "./useDebugLogs";
import { LogViewer } from "./components";
import styles from "./index.module.less";

const levels = ["error", "warning", "info", "debug"] as const;
export default function DebugPage() {
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState(false);
  const source = useRef<HTMLButtonElement>(null);
  const [displayed, setDisplayed] = useState<string[]>([]);
  const {
    backendLogs,
    initialLoading,
    backendError,
    autoRefresh,
    setAutoRefresh,
    backendNewestFirst,
    setBackendNewestFirst,
    backendLevel,
    setBackendLevel,
    backendQuery,
    setBackendQuery,
    filteredBackendLines,
    loadBackendLogs,
    handleCopyBackend,
    refreshing,
    refreshed,
    copying,
    copyError,
    copiedLines,
    invalidateCopy,
  } = useDebugLogs();
  const updateDisplayed = useCallback(
    (lines: string[]) => {
      setDisplayed(lines);
      if (!lines.length) invalidateCopy();
    },
    [invalidateCopy],
  );
  const closeDetails = (event: React.KeyboardEvent) => {
    if (expanded && event.key === "Escape" && !event.defaultPrevented) {
      event.stopPropagation();
      setExpanded(false);
      source.current?.focus();
    }
  };
  const emptyMessage = !backendLogs
    ? t("debug.backend.placeholder")
    : !backendLogs.exists
    ? t("debug.backend.notFound")
    : backendLogs.content?.trim()
    ? t("debug.noMatch")
    : t("debug.empty");
  return (
    <div className={styles.debugPage} data-settings-frame="">
      <PageHeader current={t("debug.title")} />
      <section className={styles.panel}>
        <div className={styles.bar}>
          <div className={styles.heading} onKeyDown={closeDetails}>
            <h2>{t("debug.backend.title")}</h2>
            <button
              type="button"
              ref={source}
              className={styles.source}
              aria-expanded={expanded}
              aria-controls="debug-details"
              onClick={() => setExpanded(!expanded)}
            >
              {t("debug.logInfo")}
              <ChevronDown size={16} />
            </button>
          </div>
          <div className={styles.toggles}>
            <label>
              {t("debug.backend.newestFirst")}
              <Switch
                size="small"
                aria-label={t("debug.backend.newestFirst")}
                checked={backendNewestFirst}
                onChange={setBackendNewestFirst}
              />
            </label>
            <label>
              {t("debug.backend.autoRefresh")}
              <Switch
                size="small"
                aria-label={t("debug.backend.autoRefresh")}
                checked={autoRefresh}
                onChange={setAutoRefresh}
              />
            </label>
          </div>
        </div>
        <div
          hidden={!expanded}
          id="debug-details"
          onKeyDown={closeDetails}
          tabIndex={0}
          className={styles.details}
        >
          {t("debug.desc")}
          {backendLogs?.path && (
            <code aria-label={t("debug.backend.path")}>{backendLogs.path}</code>
          )}
        </div>
        <div className={styles.tools}>
          <div className={styles.filters}>
            <Select
              className={styles.level}
              aria-label={t("debug.level.all")}
              value={backendLevel}
              onChange={setBackendLevel}
              options={[
                { value: "all" as const, label: t("debug.level.all") },
                ...levels.map((value) => ({
                  value,
                  label: value.toUpperCase(),
                })),
              ]}
              optionRender={({ data }) =>
                data.value === "all" ? (
                  data.label
                ) : (
                  <Tag
                    className={styles.levelTag}
                    color={backendLevelColor(data.value)}
                  >
                    {data.label}
                  </Tag>
                )
              }
            />
            <Input
              className={styles.search}
              value={backendQuery}
              onChange={(e) => setBackendQuery(e.target.value)}
              allowClear
              prefix={<Search size={16} />}
              placeholder={t("debug.backend.searchPlaceholder")}
              aria-label={t("debug.backend.searchPlaceholder")}
            />
          </div>
          <div className={styles.actions}>
            <Button
              aria-disabled={refreshing}
              icon={<RefreshCw size={16} />}
              onClick={() => void loadBackendLogs(true)}
            >
              {t("debug.actions.refreshBackend")}
            </Button>
            <Button
              aria-disabled={copying || !displayed.length}
              disabled={!displayed.length}
              icon={<Copy size={16} />}
              onClick={() => void handleCopyBackend(displayed.join("\n"))}
            >
              {t("debug.actions.copyBackend", { lines: displayed.length })}
            </Button>
          </div>
        </div>
        {backendError && (
          <div className={styles.error} role="alert">
            {backendError} {t(backendLogs ? "debug.retained" : "debug.retry")}
          </div>
        )}
        {copyError && (
          <div role="alert" className={styles.error}>
            {t("debug.copyFailed")}
          </div>
        )}
        <LogViewer
          key={JSON.stringify([backendNewestFirst, backendLevel, backendQuery])}
          newestFirst={backendNewestFirst}
          onDisplayedLines={updateDisplayed}
          onResume={invalidateCopy}
          lines={filteredBackendLines}
          query={backendQuery}
          loading={initialLoading}
          updatedAt={backendLogs?.updated_at}
          refreshed={refreshed}
          copiedLines={copiedLines}
          filtered={Boolean(
            backendLogs?.exists &&
              (backendQuery.trim() || backendLevel !== "all"),
          )}
          emptyMessage={emptyMessage}
        />
      </section>
    </div>
  );
}
