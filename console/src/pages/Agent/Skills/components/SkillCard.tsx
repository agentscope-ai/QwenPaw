import { activateSkill } from "./useSkillReturn";
import { ItemMenu, Picker } from "./CollectionControls";
import { InteractiveCard } from "@/components/interaction/InteractiveCard";
import React from "react";
import { Card, Switch } from "@agentscope-ai/design";

import { motion, useReducedMotion } from "motion/react";
import type { SkillSpec } from "../../../../api/types";
import { useTranslation } from "react-i18next";
import { normalizeSkillChannels } from "../../../../utils/skill";
import styles from "../index.module.less";

interface SkillCardProps {
  skill: SkillSpec;
  getChannelName?: (key: string) => string;
  selected?: boolean;
  onSelect?: () => void;
  onClick: () => void;
  onDetails: () => void;
  onUploadToPool: () => void;
  onMouseEnter?: () => void;
  onMouseLeave?: () => void;
  onToggleEnabled: (e: React.MouseEvent) => void;
  onDelete?: (e?: React.MouseEvent) => void;
}

export const SkillCard = React.memo(function SkillCard({
  skill,
  getChannelName,
  selected,
  onSelect,
  onClick,
  onDetails,
  onUploadToPool,
  onMouseEnter,
  onMouseLeave,
  onToggleEnabled,
  onDelete,
}: SkillCardProps) {
  const { t } = useTranslation();
  const batchMode = selected !== undefined;
  const reducedMotion = useReducedMotion();
  const restrictedChannels = normalizeSkillChannels(skill.channels).filter(
    (channel) => channel !== "all",
  );

  const handleToggleClick = (e: React.MouseEvent) => {
    e.stopPropagation();
    onToggleEnabled(e);
  };

  const handleCardClick = () => {
    if (batchMode && onSelect) {
      onSelect();
    } else {
      onDetails();
    }
  };

  return (
    <motion.div
      layout
      layoutId={`skill-${skill.name}`}
      transition={{
        layout: reducedMotion
          ? { duration: 0 }
          : { type: "spring", stiffness: 340, damping: 36 },
      }}
    >
      <InteractiveCard tilt={0} className={styles.skillSurface}>
        <Card
          onClick={(event) => activateSkill(event, handleCardClick)}
          onMouseEnter={() => {
            onMouseEnter?.();
          }}
          onMouseLeave={() => {
            onMouseLeave?.();
          }}
          className={`${styles.skillCard} ${
            selected ? styles.selectedCard : ""
          }`}
        >
          <div className={styles.titleRow}>
            <Picker
              skill={skill}
              active={batchMode}
              checked={!!selected}
              toggle={() => onSelect?.()}
              open={onDetails}
            />
            <h3 className={styles.skillTitle}>
              <button
                data-skill-name={skill.name}
                type="button"
                className={styles.skillNameButton}
                onClick={(event) => {
                  event.stopPropagation();
                  handleCardClick();
                }}
              >
                {skill.name}
              </button>
            </h3>
            <div className={styles.cardActions}>
              <ItemMenu
                name={skill.name}
                origin={skill.installation_origin}
                disabled={batchMode}
                edit={onClick}
                upload={onUploadToPool}
                remove={onDelete}
              />
              <Switch
                aria-label={
                  skill.name +
                  " · " +
                  t(skill.enabled ? "common.disable" : "common.enable")
                }
                checked={skill.enabled}
                disabled={batchMode}
                onClick={(_, event) =>
                  handleToggleClick(event as React.MouseEvent)
                }
              />
            </div>
          </div>
          <p className={styles.collectionDescription}>
            {skill.description || t("skills.noDescription")}
          </p>
          {restrictedChannels.length > 0 && (
            <div className={styles.skillSummaryMeta}>
              <span>
                {restrictedChannels
                  .map((ch) => getChannelName?.(ch) ?? ch)
                  .join(", ")}
              </span>
            </div>
          )}
        </Card>
      </InteractiveCard>
    </motion.div>
  );
});
