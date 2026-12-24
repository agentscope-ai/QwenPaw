import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Dropdown, Tooltip } from "antd";
import type { MenuProps } from "antd";
import { Check, ChevronDown, ShieldCheck, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import {
  approvalName,
  approvalText,
} from "@/features/session-settings/sessionBackend";

import type { HarnessApprovalPreset } from "@/api/modules/harness";
import { useIsMobile } from "../../../hooks/useIsMobile";
import { OsDrawer } from "../../../os/OsOverlay";
import drawerStyles from "./ApprovalToggle.module.less";
import styles from "./BackendApprovalToggle.module.less";

interface BackendApprovalToggleProps {
  backend: string;
  sessionId: string;
  presets: HarnessApprovalPreset[];
  onChange: (settings: Record<string, unknown>) => void;
  sessionControl?: {
    /** Says which permission applies and whether the chat or Agent set it. */
    summary?: string;
    selected?: string | null;
    save: (preset: string) => void;
  };
  className?: string;
  compact?: boolean;
}

function storageKey(backend: string, sessionId: string): string {
  return `harness-approval-${backend}-${sessionId}`;
}

export default function BackendApprovalToggle({
  backend,
  sessionId,
  presets,
  onChange,
  className,
  compact = false,
  sessionControl,
}: BackendApprovalToggleProps) {
  const { t } = useTranslation();
  const isMobile = useIsMobile();
  const localized = useMemo(
    () =>
      presets.map((preset) => ({
        ...preset,
        ...approvalText(t, backend, preset),
      })),
    [backend, presets, t],
  );
  const defaultPreset = localized[0];
  const [selectedId, setSelectedId] = useState(defaultPreset?.id ?? "");
  const [open, setOpen] = useState(false);
  const onChangeRef = useRef(onChange);
  onChangeRef.current = onChange;

  useEffect(() => {
    if (sessionControl) return;
    const saved = localStorage.getItem(storageKey(backend, sessionId));
    const selected = presets.find((item) => item.id === saved) ?? presets[0];
    setSelectedId(selected?.id ?? "");
    onChangeRef.current(selected?.settings ?? {});
  }, [backend, presets, sessionId, sessionControl]);

  const selected =
    localized.find(
      (item) =>
        item.id === (sessionControl ? sessionControl.selected : selectedId),
    ) ?? (sessionControl ? undefined : defaultPreset);
  const selectPreset = useCallback(
    (preset: HarnessApprovalPreset) => {
      setOpen(false);
      if (sessionControl) {
        sessionControl.save(preset.id);
        return;
      }
      setSelectedId(preset.id);
      localStorage.setItem(storageKey(backend, sessionId), preset.id);
      onChangeRef.current(preset.settings);
    },
    [backend, sessionId, sessionControl],
  );
  const options = useMemo(
    () =>
      localized.map((preset) => ({
        key: preset.id,
        label: (
          <div>
            <div>{preset.name}</div>
            <div className={styles.description}>{preset.description}</div>
          </div>
        ),
        onClick: () => selectPreset(preset),
      })),
    [localized, selectPreset],
  );
  const scopeHint = sessionControl
    ? t("harnessSettings.permissionScope")
    : null;
  const items: MenuProps["items"] = scopeHint
    ? [{ type: "group", label: scopeHint, children: options }]
    : options;

  if (!presets.length) return null;
  const label =
    selected?.name ??
    approvalName(t, backend, undefined, sessionControl?.selected);
  const tooltip = [
    sessionControl ? sessionControl.summary : t("agent.backend.approvalMode"),
    selected?.description,
  ]
    .filter(Boolean)
    .join(" · ");
  const trigger = (
    <button
      className={[styles.trigger, className].filter(Boolean).join(" ")}
      aria-expanded={open}
      aria-haspopup="listbox"
      aria-label={tooltip}
      onClick={isMobile ? () => setOpen((current) => !current) : undefined}
      type="button"
    >
      <ShieldCheck size={13} />
      {!compact && (
        <>
          <span data-composer-collapse-content>{label}</span>
          <ChevronDown data-composer-collapse-content size={12} />
        </>
      )}
    </button>
  );

  if (isMobile) {
    return (
      <>
        {trigger}
        <OsDrawer
          aria-label={t("agent.backend.approvalMode")}
          open={open}
          placement="bottom"
          height="auto"
          closable={false}
          destroyOnHidden
          onClose={() => setOpen(false)}
          styles={{
            body: { padding: 0, overflow: "hidden" },
            content: {
              borderRadius: "14px 14px 0 0",
              overflow: "hidden",
            },
            wrapper: { maxHeight: "min(52dvh, 430px)" },
          }}
        >
          <div className={drawerStyles.sheet}>
            <div className={drawerStyles.sheetHeader}>
              <strong>{t("agent.backend.approvalMode")}</strong>
              <button
                type="button"
                aria-label={t("common.close")}
                className={drawerStyles.closeButton}
                onClick={() => setOpen(false)}
              >
                <X size={18} />
              </button>
            </div>
            {scopeHint && <div className={styles.description}>{scopeHint}</div>}
            <div className={drawerStyles.optionList} role="listbox">
              {localized.map((preset) => {
                const presetSelected = preset.id === selected?.id;
                return (
                  <button
                    type="button"
                    role="option"
                    aria-selected={presetSelected}
                    className={`${drawerStyles.option} ${
                      presetSelected ? drawerStyles.optionSelected : ""
                    }`}
                    data-preset-id={preset.id}
                    key={preset.id}
                    onClick={() => selectPreset(preset)}
                  >
                    <span className={drawerStyles.optionIcon}>
                      <ShieldCheck size={15} />
                    </span>
                    <span className={drawerStyles.optionCopy}>
                      <strong>{preset.name}</strong>
                      <small>{preset.description}</small>
                    </span>
                    {presetSelected && <Check size={16} />}
                  </button>
                );
              })}
            </div>
          </div>
        </OsDrawer>
      </>
    );
  }

  return (
    <Tooltip title={tooltip}>
      <Dropdown
        menu={{ items, selectedKeys: selected ? [selected.id] : [] }}
        trigger={["click"]}
        open={open}
        onOpenChange={setOpen}
      >
        {trigger}
      </Dropdown>
    </Tooltip>
  );
}
