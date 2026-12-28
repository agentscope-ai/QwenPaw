import { activateSkill } from "../../../Agent/Skills/components/useSkillReturn";
import { Picker } from "../../../Agent/Skills/components/CollectionControls";
import { useTranslation } from "react-i18next";
import { PoolSkillActions, type PoolSkillItemProps } from "./PoolSkillCard";
import styles from "../index.module.less";

export function PoolSkillListItem({
  isSelected,
  onToggleSelect,
  ...actions
}: PoolSkillItemProps) {
  const { skill, batchModeEnabled, onDetails } = actions;
  const { t } = useTranslation();
  const select = () => onToggleSelect(skill.name);
  const inspect = () => onDetails(skill);
  const activate = batchModeEnabled ? select : inspect;

  return (
    <div
      className={[styles.skillListItem, isSelected && styles.selectedListItem]
        .filter(Boolean)
        .join(" ")}
      onClick={(event) => {
        activateSkill(event, activate);
      }}
    >
      <Picker
        skill={skill}
        active={batchModeEnabled}
        checked={isSelected}
        toggle={select}
        open={inspect}
      />
      <div className={styles.listItemLeft}>
        <div className={styles.listItemInfo}>
          <div className={styles.listItemHeader}>
            <button
              data-skill-name={skill.name}
              type="button"
              className={styles.poolName}
              onClick={(event) => {
                event.stopPropagation();
                activate();
              }}
            >
              {skill.name}
            </button>
          </div>
          <p className={styles.listItemDesc}>
            {skill.description || t("skills.noDescription")}
          </p>
        </div>
      </div>
      <div className={styles.listItemRight}>
        <PoolSkillActions {...actions} />
      </div>
    </div>
  );
}
