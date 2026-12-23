import {
  Bot,
  Boxes,
  CircleDot,
  Rocket,
  Settings2,
  Sparkles,
  Target,
  X,
} from "lucide-react";
import { Popover, Tooltip } from "antd";
import { useMemo, useRef, useEffect, type ReactElement } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate, useInRouterContext } from "react-router-dom";

import type { LoopModeInfo } from "../../stores/loopStore";
import { ADVISOR_LOOP_MODE_ID } from "../../constants/loopMode";

import { OsDrawer } from "../../os/OsOverlay";
import { InlineMarkdown } from "../Markdown/InlineMarkdown";
import {
  resolveLoopModeDescriptionMarkdown,
  resolveLoopModeName,
} from "../../utils/loopModeDescription";

import styles from "./index.module.less";

export function ModeIcon({
  mode,
  size = 14,
}: {
  mode: LoopModeInfo;
  size?: number;
}) {
  if (mode.id === ADVISOR_LOOP_MODE_ID) return <Bot size={size} />;
  if (mode.id === "goal") return <Target size={size} />;
  if (mode.id === "mission") return <Rocket size={size} />;
  if (mode.source === "custom") return <Sparkles size={size} />;
  if (mode.source === "plugin") return <Boxes size={size} />;
  return <CircleDot size={size} />;
}

function SettingsButton({ close, mobile }: { close(): void; mobile: boolean }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const button = (
    <button
      aria-label={t("loop.gotoSettings")}
      className={styles.settingsButton}
      onClick={() => {
        close();
        navigate("/agent-config?tab=agentLoop");
      }}
      type="button"
    >
      <Settings2 size={16} />
    </button>
  );
  return mobile ? (
    button
  ) : (
    <Tooltip title={t("loop.gotoSettings")}>{button}</Tooltip>
  );
}
export function LoopModePanel({
  availableModes,
  selectedId,
  open,
  setOpen,
  switching,
  onSelect,
  catalogError,
  switchError,
  onRetry,
  triggerButton,
  isMobile,
}: {
  availableModes: readonly LoopModeInfo[];
  selectedId: string;
  open: boolean;
  setOpen(open: boolean): void;
  switching: boolean;
  onSelect(mode: LoopModeInfo): void;
  catalogError?: boolean;
  switchError?: boolean;
  onRetry?(): void;
  triggerButton: ReactElement;
  isMobile: boolean;
}) {
  const { t, i18n } = useTranslation();
  const lang = i18n.language || "en";
  const inRouter = useInRouterContext();
  const builtInModes = useMemo(
    () => availableModes.filter((mode) => mode.source === "builtin"),
    [availableModes],
  );
  const extendedModes = useMemo(
    () => availableModes.filter((mode) => mode.source !== "builtin"),
    [availableModes],
  );

  const renderGroup = (title: string, modes: LoopModeInfo[]) => {
    if (modes.length === 0) return null;
    return (
      <section className={styles.modeGroup}>
        <div className={styles.groupLabel}>{title}</div>
        {modes.map((mode) => {
          const selected = mode.id === selectedId;
          return (
            <button
              aria-selected={selected}
              className={`${styles.modeOption} ${
                selected ? styles.selected : ""
              }`}
              key={mode.id}
              disabled={switching}
              onClick={() => onSelect(mode)}
              aria-label={resolveLoopModeName(mode, t, lang)}
              role="option"
              type="button"
            >
              <span className={styles.optionIcon}>
                <ModeIcon mode={mode} size={16} />
              </span>
              <span className={styles.optionCopy}>
                <span className={styles.optionName}>
                  {resolveLoopModeName(mode, t, lang)}
                </span>
                <span className={styles.optionDescription}>
                  <InlineMarkdown
                    markdown={resolveLoopModeDescriptionMarkdown(mode, t, lang)}
                  />
                </span>
              </span>
              {selected ? <CircleDot size={15} /> : null}
            </button>
          );
        })}
      </section>
    );
  };

  const panel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open || isMobile) return;
    const trigger = document.activeElement;
    const option =
      panel.current?.querySelector<HTMLButtonElement>(
        '[aria-selected="true"]:enabled',
      ) ??
      panel.current?.querySelector<HTMLButtonElement>(
        '[role="option"]:enabled',
      );
    option?.focus({ preventScroll: true });
    const menu = panel.current;
    return () => {
      if (
        trigger instanceof HTMLButtonElement &&
        menu?.contains(document.activeElement)
      )
        trigger.focus({ preventScroll: true });
    };
  }, [open, isMobile]);
  const content = (
    <div
      ref={panel}
      className={styles.modeMenu}
      onKeyDown={(event) => {
        if (event.key === "Escape") {
          event.stopPropagation();
          setOpen(false);
          return;
        }
        if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
        const items = Array.from(
          event.currentTarget.querySelectorAll<HTMLButtonElement>(
            '[role="option"]:enabled',
          ),
        );
        if (!items.length) return;
        event.preventDefault();
        const index = items.indexOf(
          document.activeElement as HTMLButtonElement,
        );
        items[
          (index + (event.key === "ArrowDown" ? 1 : -1) + items.length) %
            items.length
        ].focus();
      }}
    >
      <div className={styles.menuHeader}>
        <div>
          <div className={styles.menuTitle}>{t("loop.selectorTitle")}</div>
          <div className={styles.menuHint}>{t("loop.selectorHint")}</div>
        </div>
        <div className={styles.menuActions}>
          {inRouter && (
            <SettingsButton mobile={isMobile} close={() => setOpen(false)} />
          )}
          {isMobile && (
            <button
              aria-label={t("common.close")}
              className={styles.settingsButton}
              onClick={() => setOpen(false)}
              type="button"
            >
              <X size={18} />
            </button>
          )}
        </div>
      </div>
      <div className={styles.modeList} role="listbox">
        {renderGroup(t("loop.builtInModes"), builtInModes)}
        {renderGroup(t("loop.customModes"), extendedModes)}
        {catalogError ? (
          <div className={styles.menuError}>
            <span>{t("loop.loadError")}</span>
            <button onClick={() => void onRetry?.()} type="button">
              {t("loop.retry")}
            </button>
          </div>
        ) : null}
        {switchError ? (
          <div className={styles.menuError}>{t("loop.switchError")}</div>
        ) : null}
      </div>
    </div>
  );

  if (isMobile) {
    return (
      <>
        {triggerButton}
        <OsDrawer
          aria-label={t("loop.selectorTitle")}
          open={open}
          placement="bottom"
          height="auto"
          closable={false}
          destroyOnHidden
          rootClassName={styles.modeDrawer}
          onClose={() => setOpen(false)}
          styles={{
            body: { padding: 0, overflow: "hidden" },
            content: {
              borderRadius: "14px 14px 0 0",
              overflow: "hidden",
            },
            wrapper: { maxHeight: "min(48dvh, 400px)" },
          }}
        >
          {content}
        </OsDrawer>
      </>
    );
  }

  return (
    <>
      <Popover
        arrow={false}
        content={content}
        onOpenChange={setOpen}
        open={open}
        classNames={{ root: styles.modePopover }}
        placement="topLeft"
        trigger="click"
      >
        {triggerButton}
      </Popover>
    </>
  );
}
