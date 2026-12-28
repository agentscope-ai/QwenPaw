import { activateSkill } from "../../../Agent/Skills/components/useSkillReturn";
import {
  ItemMenu,
  Picker,
} from "../../../Agent/Skills/components/CollectionControls";
import { InteractiveCard } from "@/components/interaction/InteractiveCard";
import { Tooltip, type MenuProps } from "antd";
import { Check, History, RefreshCw, Send } from "lucide-react";
import { motion, useReducedMotion } from "motion/react";
import { useTranslation } from "react-i18next";
import type { PoolSkillSpec } from "../../../../api/types";
import { getPoolBuiltinStatusLabel, isSkillBuiltin } from "@/utils/skill";
import cardStyles from "./PoolSkillCard.module.less";

export interface PoolSkillItemProps {
  skill: PoolSkillSpec;
  isSelected: boolean;
  batchModeEnabled: boolean;
  automationPending?: boolean;
  onToggleSelect: (name: string) => void;
  onDetails: (skill: PoolSkillSpec) => void;
  onEdit: (skill: PoolSkillSpec) => void;
  onBroadcast: (skill: PoolSkillSpec) => void;
  onDelete: (skill: PoolSkillSpec) => void;
  onUpdate: (skill: PoolSkillSpec, opener: HTMLButtonElement) => void;
  onAutomationQuickAction: (
    skill: PoolSkillSpec,
    setting: "auto_sync" | "auto_update",
  ) => void | Promise<void>;
}

export function PoolSkillActions({
  skill,
  batchModeEnabled,
  automationPending = false,
  onDetails,
  onEdit,
  onBroadcast,
  onDelete,
  onUpdate,
  onAutomationQuickAction,
}: Omit<PoolSkillItemProps, "isSelected" | "onToggleSelect">) {
  const { t } = useTranslation();
  const builtin = isSkillBuiltin(skill.source);
  const status = skill.sync_status;
  const canUpdate = builtin && status === "outdated";
  const needsAttention = !!status && status !== "-" && status !== "synced";
  const automationItem = (
    setting: "auto_sync" | "auto_update",
    label: string,
  ) => ({
    key: setting,
    icon:
      setting === "auto_sync" ? <RefreshCw size={15} /> : <History size={15} />,
    label: (
      <span className={cardStyles.menuAction}>
        {label}
        {skill[setting] && <Check size={14} aria-label={t("common.enabled")} />}
      </span>
    ),
    disabled: automationPending,
    onClick: () => void onAutomationQuickAction(skill, setting),
  });
  const items: MenuProps["items"] = [
    {
      key: "broadcast",
      label: t("skillPool.broadcast"),
      icon: <Send size={15} />,
      disabled: automationPending,
      onClick: ({ domEvent }) => {
        // Enter must not activate Cancel when the dialog takes focus.
        domEvent.preventDefault();
        onBroadcast(skill);
      },
    },
    { type: "divider" },
    automationItem("auto_sync", t("skillPool.autoSync")),
    ...(builtin
      ? [automationItem("auto_update", t("skillPool.builtinAutoUpdate"))]
      : []),
  ];

  return (
    <>
      {canUpdate ? (
        <Tooltip
          placement="bottom"
          trigger={["hover", "focus"]}
          title={
            skill.latest_version_text
              ? (skill.version_text ? skill.version_text + " → " : "") +
                skill.latest_version_text
              : null
          }
        >
          <button
            type="button"
            className={cardStyles.updateAction}
            aria-label={t("skillPool.updateNow") + " · " + skill.name}
            disabled={automationPending || batchModeEnabled}
            onClick={(event) => {
              event.stopPropagation();
              onUpdate(skill, event.currentTarget);
            }}
          >
            <RefreshCw size={14} aria-hidden="true" />
            {t("skillPool.updateNow")}
          </button>
        </Tooltip>
      ) : needsAttention ? (
        <button
          type="button"
          data-skill-trigger={skill.name}
          className={cardStyles.riskAction}
          title={
            status === "removed" ? t("skillPool.statusRemovedHint") : undefined
          }
          disabled={batchModeEnabled}
          onClick={(event) => {
            event.stopPropagation();
            onDetails(skill);
          }}
        >
          {getPoolBuiltinStatusLabel(status, t)}
        </button>
      ) : null}
      <ItemMenu
        name={skill.name}
        origin={skill.installation_origin}
        disabled={batchModeEnabled}
        edit={() => onEdit(skill)}
        remove={() => onDelete(skill)}
        pending={automationPending}
        items={items}
      />
    </>
  );
}

export function PoolSkillCard({
  isSelected,
  onToggleSelect,
  ...actions
}: PoolSkillItemProps) {
  const { skill, batchModeEnabled, onDetails } = actions;
  const { t } = useTranslation();
  const reduced = useReducedMotion();
  const select = () => onToggleSelect(skill.name);
  const inspect = () => onDetails(skill);
  const activate = batchModeEnabled ? select : inspect;

  return (
    <motion.div
      layout
      transition={{
        layout: reduced
          ? { duration: 0 }
          : { type: "spring", stiffness: 340, damping: 36 },
      }}
    >
      <InteractiveCard
        tilt={0}
        className={cardStyles.card}
        onClick={(event) => {
          activateSkill(event, activate);
        }}
        data-selected={isSelected || undefined}
      >
        <div className={cardStyles.heading}>
          <Picker
            skill={skill}
            active={batchModeEnabled}
            checked={isSelected}
            toggle={select}
            open={inspect}
          />
          <h3 className={cardStyles.title}>
            <button
              data-skill-name={skill.name}
              type="button"
              onClick={(event) => {
                event.stopPropagation();
                activate();
              }}
            >
              {skill.name}
            </button>
          </h3>
          <div className={cardStyles.actions}>
            <PoolSkillActions {...actions} />
          </div>
        </div>
        <p className={cardStyles.description}>
          {skill.description || t("skills.noDescription")}
        </p>
      </InteractiveCard>
    </motion.div>
  );
}
