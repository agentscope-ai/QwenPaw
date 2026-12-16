import { Repeat2 } from "lucide-react";
import styles from "./ConversationComposer.module.less";
import { SettingsFeedback } from "./SettingsFeedback";
import { ADVISOR_LOOP_MODE_ID } from "../../../../constants/loopMode";
import { useTranslation } from "react-i18next";
import {
  resolveLoopModeName,
  resolveLoopModeDescriptionMarkdown,
} from "../../../../utils/loopModeDescription";
import type { ConversationLoopSnapshot } from "../../runtime/loop";

export function ConversationLoop({
  snapshot,
  disabled,
  onSelect,
  onRefresh,
  onExitAdvisor,
}: {
  snapshot: ConversationLoopSnapshot;
  disabled: boolean;
  onSelect(id: string): void;
  onRefresh(): void;
  onExitAdvisor(id: string): void;
}) {
  const { t, i18n } = useTranslation();
  const active = snapshot.active && snapshot.state !== "idle";
  const canExit =
    snapshot.state === "awaiting_user" &&
    snapshot.active?.id === ADVISOR_LOOP_MODE_ID;
  const modes =
    snapshot.active &&
    !snapshot.modes.some((mode) => mode.id === snapshot.active?.id)
      ? [...snapshot.modes, snapshot.active]
      : snapshot.modes;
  return (
    <div>
      {active && !canExit ? (
        <span role="status">
          {resolveLoopModeName(snapshot.active!, t, i18n.language)} ·{" "}
          {snapshot.state === "unknown"
            ? t("chat.loopUnknown", "模式状态待确认")
            : t(`loop.${snapshot.state}`)}
        </span>
      ) : (
        <label title={t("loop.selectorTitle")}>
          <span className={styles.loopLabel}>{t("loop.selectorTitle")}</span>
          <Repeat2 className={styles.loopIcon} size={16} aria-hidden="true" />
          <select
            aria-label={t("loop.selectorAria")}
            value={canExit ? ADVISOR_LOOP_MODE_ID : snapshot.selectedId}
            disabled={
              disabled ||
              snapshot.loading ||
              snapshot.switching ||
              (!canExit && snapshot.state !== "idle")
            }
            onChange={(event) =>
              canExit
                ? onExitAdvisor(event.target.value)
                : onSelect(event.target.value)
            }
          >
            {modes.map((mode) => (
              <option
                key={mode.id}
                value={mode.id}
                title={resolveLoopModeDescriptionMarkdown(
                  mode,
                  t,
                  i18n.language,
                )}
              >
                {resolveLoopModeName(mode, t, i18n.language)}
              </option>
            ))}
          </select>
        </label>
      )}
      {(snapshot.error !== undefined ||
        (snapshot.state === "unknown" && !snapshot.loading && !disabled)) && (
        <SettingsFeedback
          label={t("chat.loopUnknown")}
          detail={
            snapshot.error instanceof Error
              ? snapshot.error.message
              : snapshot.error != null
              ? String(snapshot.error)
              : undefined
          }
          retryLabel={t("chat.refreshLoop")}
          disabled={disabled || snapshot.loading || snapshot.switching}
          onRetry={onRefresh}
        />
      )}
    </div>
  );
}
