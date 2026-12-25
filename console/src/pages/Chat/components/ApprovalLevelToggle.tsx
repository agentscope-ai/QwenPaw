import React, {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { Dropdown, Tooltip } from "antd";
import type { MenuProps } from "antd";
import {
  AlertTriangle,
  Ban,
  Check,
  CheckCircle,
  ChevronDown,
  Shield,
  X,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import {
  LEVELS,
  approvalStorageKey,
  savedApprovalLevel,
  normalizeLevel,
  nativeApprovalName,
  type ToolExecutionLevel,
} from "../../../utils/approval";
import { useIsMobile } from "../../../hooks/useIsMobile";
import { OsDrawer } from "../../../os/OsOverlay";
import drawerStyles from "./ApprovalToggle.module.less";

const LEVEL_META: Record<
  ToolExecutionLevel,
  { color: string; icon: React.ReactNode }
> = {
  STRICT: { color: "#ff4d4f", icon: <Ban size={12} /> },
  SMART: { color: "#faad14", icon: <AlertTriangle size={12} /> },
  JEV: { color: "#722ed1", icon: <AlertTriangle size={12} /> },
  AUTO: { color: "var(--app-accent-text)", icon: <Shield size={12} /> },
  OFF: { color: "#52c41a", icon: <CheckCircle size={12} /> },
};

interface ApprovalLevelToggleProps {
  /** Agent-scoped draft key or canonical Chat UUID. */
  sessionId: string;
  /** Default level from GET /workspace/running-config */
  runningConfigApprovalLevel: ToolExecutionLevel;
  /** Undefined while the decision model configuration is loading. */
  decisionModelConfigured?: boolean;
  /** null = no session override, backend uses running-config */
  onChange?: (sessionOverride: ToolExecutionLevel | null) => void;
  sessionControl?: {
    selected?: ToolExecutionLevel;
    save: (level: ToolExecutionLevel) => void;
    disabled: boolean;
  };
  compact?: boolean;
  className?: string;
}

const ApprovalLevelToggle: React.FC<ApprovalLevelToggleProps> = ({
  sessionId,
  runningConfigApprovalLevel,
  decisionModelConfigured,
  onChange,
  sessionControl,
  compact = false,
  className,
}) => {
  const { t } = useTranslation();
  const isMobile = useIsMobile();
  const [open, setOpen] = useState(false);
  const [localLevel, setSessionLevel] = useState<ToolExecutionLevel | null>(
    null,
  );
  const onChangeRef = useRef(onChange);
  onChangeRef.current = onChange;

  useEffect(() => {
    setSessionLevel(savedApprovalLevel(sessionId));
  }, [sessionId]);

  const availableLevel = (level: ToolExecutionLevel) =>
    level === "JEV" && decisionModelConfigured === false ? "STRICT" : level;
  const defaultLevel = availableLevel(runningConfigApprovalLevel);
  const sessionLevel = sessionControl?.selected ?? localLevel;
  const requestedLevel = sessionLevel ?? runningConfigApprovalLevel;
  const effectiveLevel = availableLevel(requestedLevel);
  const effectiveOverride =
    effectiveLevel === requestedLevel ? sessionLevel : effectiveLevel;
  const meta = LEVEL_META[effectiveLevel];

  useEffect(() => {
    onChangeRef.current?.(effectiveOverride);
  }, [effectiveOverride]);

  const handleSelect = useCallback(
    (level: ToolExecutionLevel) => {
      if (level === "JEV" && decisionModelConfigured !== true) return;
      setOpen(false);
      if (sessionControl) {
        if (!sessionControl.disabled) sessionControl.save(level);
        return;
      }
      setSessionLevel(level);
      localStorage.setItem(approvalStorageKey(sessionId), level);
      onChangeRef.current?.(level);
    },
    [decisionModelConfigured, sessionId, sessionControl],
  );

  const optionName = useCallback(
    (level: ToolExecutionLevel) => (
      <>
        {nativeApprovalName(t, level)}
        {level === defaultLevel && (
          <small
            style={{ marginInlineStart: 8, color: "var(--app-text-secondary)" }}
          >
            {t("agent.backend.defaultBadge")}
          </small>
        )}
      </>
    ),
    [defaultLevel, t],
  );
  const menuItems: MenuProps["items"] = useMemo(() => {
    const items: MenuProps["items"] = [];

    for (const lv of LEVELS) {
      const m = LEVEL_META[lv];
      const name = optionName(lv);
      const desc = t(
        `agentConfig.toolExecutionLevel.${lv.toLowerCase()}Desc`,
        "",
      );
      const unavailable = lv === "JEV" && decisionModelConfigured !== true;
      items.push({
        key: lv,
        label: (
          <Tooltip
            title={
              unavailable
                ? t("agentConfig.toolExecutionLevel.jevRequiresDecision")
                : undefined
            }
            placement="right"
          >
            <div
              aria-disabled={unavailable}
              style={{ opacity: unavailable ? 0.45 : 1 }}
            >
              <div>{name}</div>
              {desc && (
                <div style={{ fontSize: 12, color: "#999", marginTop: 2 }}>
                  {desc}
                </div>
              )}
            </div>
          </Tooltip>
        ),
        icon: React.cloneElement(m.icon as React.ReactElement, {
          style: {
            color: m.color,
            marginTop: desc ? 4 : 0,
            opacity: unavailable ? 0.45 : 1,
          },
        }),
        onClick: () => handleSelect(lv),
      });
    }

    return sessionControl
      ? [
          {
            type: "group",
            label: t("harnessSettings.permissionScope"),
            children: items,
          },
        ]
      : items;
  }, [decisionModelConfigured, handleSelect, optionName, sessionControl, t]);

  const trigger = (
    <button
      className={[drawerStyles.trigger, className].filter(Boolean).join(" ")}
      disabled={sessionControl?.disabled}
      aria-expanded={open}
      aria-haspopup="listbox"
      aria-label={t("agentConfig.toolExecutionLevelTitle")}
      onClick={isMobile ? () => setOpen((current) => !current) : undefined}
      type="button"
      style={{
        cursor: "pointer",
        userSelect: "none",
        borderColor: meta.color,
        color: meta.color,
        transition: "all 0.2s",
        display: "inline-flex",
        alignItems: "center",
        gap: 4,
        lineHeight: "22px",
        width: compact ? 30 : undefined,
        height: compact ? 30 : undefined,
        padding: compact ? 0 : undefined,
        marginInlineEnd: 0,
        justifyContent: "center",
      }}
    >
      {meta.icon}
      {!compact && (
        <>
          <span data-composer-collapse-content>
            {nativeApprovalName(t, effectiveLevel)}
          </span>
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
          aria-label={t("agentConfig.toolExecutionLevelTitle")}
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
              <strong>{t("agentConfig.toolExecutionLevelTitle")}</strong>
              <button
                type="button"
                aria-label={t("common.close")}
                className={drawerStyles.closeButton}
                onClick={() => setOpen(false)}
              >
                <X size={18} />
              </button>
            </div>
            {sessionControl && (
              <small>{t("harnessSettings.permissionScope")}</small>
            )}
            <div className={drawerStyles.optionList} role="listbox">
              {LEVELS.map((level) => {
                const levelMeta = LEVEL_META[level];
                const name = optionName(level);
                const description = t(
                  `agentConfig.toolExecutionLevel.${level.toLowerCase()}Desc`,
                  "",
                );
                const selected = level === effectiveLevel;
                const unavailable =
                  level === "JEV" && decisionModelConfigured !== true;
                return (
                  <button
                    type="button"
                    role="option"
                    aria-selected={selected}
                    disabled={unavailable}
                    className={`${drawerStyles.option} ${
                      selected ? drawerStyles.optionSelected : ""
                    }`}
                    data-level={level}
                    key={level}
                    onClick={() => handleSelect(level)}
                  >
                    <span
                      className={drawerStyles.optionIcon}
                      style={{ color: levelMeta.color }}
                    >
                      {levelMeta.icon}
                    </span>
                    <span className={drawerStyles.optionCopy}>
                      <strong>{name}</strong>
                      {description && <small>{description}</small>}
                      {unavailable && (
                        <small>
                          {t(
                            "agentConfig.toolExecutionLevel.jevRequiresDecision",
                          )}
                        </small>
                      )}
                    </span>
                    {selected && <Check size={16} />}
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
    <Tooltip title={t("agentConfig.toolExecutionLevelTooltip")}>
      <Dropdown
        menu={{ items: menuItems, selectedKeys: [effectiveLevel] }}
        trigger={["click"]}
        open={open}
        onOpenChange={setOpen}
      >
        {trigger}
      </Dropdown>
    </Tooltip>
  );
};

export { normalizeLevel };
export default ApprovalLevelToggle;
