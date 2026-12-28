import { useEffect, useRef, useState } from "react";
import { Input, Select } from "@agentscope-ai/design";
import { Popover } from "antd";
import { Search, SlidersHorizontal } from "lucide-react";
import { useTranslation } from "react-i18next";
import { getChannelLabel } from "@/utils/channel";
import type { Scope } from "./constants";
import styles from "../index.module.less";

interface FilterBarProps {
  filterUserId: string;
  filterChannel: string;
  filterTitle: string;
  uniqueChannels: string[];
  onTitleChange: (value: string) => void;
  onApply: (scope: Scope) => void;
}

export function FilterBar({
  filterUserId,
  filterChannel,
  filterTitle,
  uniqueChannels,
  onTitleChange,
  onApply,
}: FilterBarProps) {
  const { t } = useTranslation();
  const root = useRef<HTMLDivElement>(null);
  const form = useRef<HTMLFormElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  const [user, setUser] = useState(filterUserId);
  const [channel, setChannel] = useState(filterChannel);
  const change = (next: boolean) => {
    if (next) {
      setUser(filterUserId);
      setChannel(filterChannel);
    }
    setOpen(next);
  };
  const close = () => {
    setOpen(false);
    trigger.current?.focus();
  };
  useEffect(() => {
    const shortcut = (e: KeyboardEvent) => {
      if (
        e.key !== "/" ||
        e.ctrlKey ||
        e.altKey ||
        e.metaKey ||
        e.shiftKey ||
        e.defaultPrevented ||
        e.isComposing ||
        open ||
        (e.target instanceof HTMLElement &&
          (e.target.isContentEditable ||
            e.target.closest('input,textarea,select,[role="combobox"]'))) ||
        document.querySelector(
          '[role="dialog"]:not([aria-hidden="true"]),[aria-haspopup][aria-expanded="true"]',
        )
      )
        return;
      const input = root.current?.querySelector("input");
      if (input?.getClientRects().length) {
        e.preventDefault();
        input.focus();
      }
    };
    document.addEventListener("keydown", shortcut);
    return () => document.removeEventListener("keydown", shortcut);
  }, [open]);
  const panel = (
    <form
      ref={form}
      className={styles.panel}
      onSubmit={(e) => {
        e.preventDefault();
        onApply({ user, channel });
        close();
      }}
      onKeyDown={(e) => {
        if (
          e.key === "Tab" &&
          ((e.shiftKey && e.target === form.current?.querySelector("input")) ||
            (!e.shiftKey &&
              e.target ===
                form.current?.querySelector('button[type="submit"]')))
        ) {
          e.preventDefault();
          close();
          return;
        }
        if (
          e.key === "Escape" &&
          !e.defaultPrevented &&
          !e.nativeEvent.isComposing &&
          !(e.target as HTMLElement).closest('[aria-expanded="true"]')
        ) {
          e.stopPropagation();
          close();
        }
      }}
    >
      <strong>{t("skills.refine")}</strong>
      <label>
        {t("sessions.userId")}
        <Input
          placeholder={t("sessions.filterUserId")}
          aria-label={t("sessions.filterUserId")}
          value={user}
          onChange={(e) => setUser(e.target.value)}
          allowClear
          className="sessions-filter-input"
          style={{ width: "100%" }}
        />
      </label>
      <div>
        {t("sessions.channel")}
        <Select
          aria-label={t("sessions.filterChannel")}
          placeholder={t("sessions.filterChannel")}
          allowClear
          className="sessions-filter-select"
          style={{ width: "100%" }}
          value={channel || undefined}
          onChange={(value) => setChannel(value || "")}
          getPopupContainer={(el) => el.parentElement!}
        >
          {uniqueChannels.map((key) => (
            <Select.Option key={key} value={key}>
              {getChannelLabel(key, t)}
            </Select.Option>
          ))}
        </Select>
      </div>
      <div className={styles.between}>
        <button
          type="button"
          className={styles.link}
          onClick={() => {
            onApply({ user: "", channel: "" });
            close();
          }}
        >
          {t("common.reset")}
        </button>
        <button type="submit" className={styles.apply}>
          {t("sessions.apply")}
        </button>
      </div>
    </form>
  );
  return (
    <div className={styles.filterBar} ref={root}>
      <Input
        placeholder={t("sessions.filterTitle")}
        aria-label={t("sessions.filterTitle")}
        value={filterTitle}
        onChange={(e) => onTitleChange(e.target.value)}
        allowClear
        prefix={<Search size={16} aria-hidden />}
        suffix={!filterTitle ? <kbd>/</kbd> : null}
        className="sessions-filter-input"
        style={{ width: "100%" }}
      />
      <Popover
        placement="bottomRight"
        trigger="click"
        arrow={false}
        open={open}
        onOpenChange={change}
        afterOpenChange={(visible) => {
          if (visible && !form.current?.contains(document.activeElement))
            form.current
              ?.querySelector("input")
              ?.focus({ preventScroll: true });
        }}
        destroyOnHidden
        content={panel}
      >
        <button
          ref={trigger}
          onKeyDown={(event) => {
            // Handle input during the popover opening animation.
            if (!open) return;
            if (event.key === "Escape") {
              event.stopPropagation();
              close();
            } else if (event.key === "Tab" && !event.shiftKey) {
              event.preventDefault();
              form.current?.querySelector("input")?.focus();
            }
          }}
          className={styles.control}
          aria-expanded={open}
          aria-label={t("skills.refine")}
          data-filtered={!!(filterUserId || filterChannel)}
        >
          <SlidersHorizontal size={16} />
          <span className={styles.optional}>{t("skills.refine")}</span>
        </button>
      </Popover>
    </div>
  );
}
