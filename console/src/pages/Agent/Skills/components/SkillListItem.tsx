import { activateSkill } from "./useSkillReturn";
import { ItemMenu, Picker } from "./CollectionControls";
import { Switch } from "@agentscope-ai/design";
import { useTranslation } from "react-i18next";
import type { SkillSpec } from "../../../../api/types";
import { normalizeSkillChannels } from "@/utils/skill";
import { motion, useReducedMotion } from "motion/react";
import styles from "../index.module.less";

interface SkillListItemProps {
  skill: SkillSpec;
  getChannelName?: (key: string) => string;
  batchModeEnabled: boolean;
  isSelected: boolean;
  onSelect: () => void;
  onClick: () => void;
  onDetails: () => void;
  onUploadToPool: () => void;
  onToggleEnabled: () => Promise<void>;
  onDelete: () => void;
}

export function SkillListItem({
  skill,
  getChannelName,
  batchModeEnabled,
  isSelected,
  onSelect,
  onClick,
  onDetails,
  onUploadToPool,
  onToggleEnabled,
  onDelete,
}: SkillListItemProps) {
  const { t } = useTranslation();
  const reducedMotion = useReducedMotion();

  const channels = normalizeSkillChannels(skill.channels)
    .filter((channel) => channel !== "all")
    .map((channel) => getChannelName?.(channel) ?? channel)
    .join(", ");
  const activateRow = batchModeEnabled ? onSelect : onDetails;

  return (
    <motion.div
      layout
      layoutId={`skill-${skill.name}`}
      transition={{
        layout: reducedMotion
          ? { duration: 0 }
          : { type: "spring", stiffness: 340, damping: 36 },
      }}
      className={`${styles.skillListItem} ${
        isSelected ? styles.selectedListItem : ""
      }`}
      onClick={(event) => activateSkill(event, activateRow)}
    >
      <Picker
        skill={skill}
        active={batchModeEnabled}
        checked={isSelected}
        toggle={onSelect}
        open={onDetails}
      />
      <div className={styles.listItemLeft}>
        <div className={styles.listItemInfo}>
          <div className={styles.listItemHeader}>
            <button
              data-skill-name={skill.name}
              type="button"
              className={styles.skillNameButton}
              onClick={(event) => {
                event.stopPropagation();
                activateRow();
              }}
            >
              {skill.name}
            </button>
            {channels && (
              <span className={styles.channelBadge}>{channels}</span>
            )}
          </div>
          <div className={styles.collectionDescription}>
            {skill.description || t("skills.noDescription")}
          </div>
        </div>
      </div>
      <div className={styles.listItemRight}>
        <ItemMenu
          name={skill.name}
          origin={skill.installation_origin}
          disabled={batchModeEnabled}
          edit={onClick}
          upload={onUploadToPool}
          remove={onDelete}
        />
        <span onClick={(e) => e.stopPropagation()}>
          <Switch
            aria-label={`${t(
              skill.enabled ? "common.disable" : "common.enable",
            )}: ${skill.name}`}
            checked={skill.enabled}
            disabled={batchModeEnabled}
            onChange={onToggleEnabled}
          />
        </span>
      </div>
    </motion.div>
  );
}
