import { useEffect, useState } from "react";
import {
  LoopModePanel,
  ModeIcon,
} from "../../../../components/LoopInput/LoopModePanel";
import { useIsMobile } from "../../../../hooks/useIsMobile";
import { ChevronDown } from "lucide-react";
import { DEFAULT_LOOP_MODE } from "../../../../stores/loopStore";
import styles from "./ConversationComposer.module.less";
import { SettingsFeedback } from "./SettingsFeedback";
import { ADVISOR_LOOP_MODE_ID } from "../../../../constants/loopMode";
import { useTranslation } from "react-i18next";
import { resolveLoopModeName } from "../../../../utils/loopModeDescription";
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
  const isMobile = useIsMobile();
  const [open, setOpen] = useState(false);
  const active = snapshot.active && snapshot.state !== "idle";
  const canExit =
    snapshot.state === "awaiting_user" &&
    snapshot.active?.id === ADVISOR_LOOP_MODE_ID;
  const modes =
    snapshot.active &&
    !snapshot.modes.some((mode) => mode.id === snapshot.active?.id)
      ? [...snapshot.modes, snapshot.active]
      : snapshot.modes;
  const selectedId = canExit ? ADVISOR_LOOP_MODE_ID : snapshot.selectedId;
  const selected = modes.find((mode) => mode.id === selectedId);
  const name = selected
    ? resolveLoopModeName(selected, t, i18n.language)
    : t("loop.selectorTitle");
  const locked =
    disabled ||
    snapshot.loading ||
    snapshot.switching ||
    (!canExit && snapshot.state !== "idle");
  useEffect(() => {
    if (locked) setOpen(false);
  }, [locked]);
  return (
    <>
      {active && !canExit ? (
        <span role="status">
          {resolveLoopModeName(snapshot.active!, t, i18n.language)} ·{" "}
          {snapshot.state === "unknown"
            ? t("chat.loopUnknown", "模式状态待确认")
            : t(`loop.${snapshot.state}`)}
        </span>
      ) : (
        <LoopModePanel
          availableModes={modes}
          selectedId={selectedId}
          switching={locked}
          isMobile={isMobile}
          open={open && !locked}
          setOpen={setOpen}
          onSelect={({ id }) => {
            setOpen(false);
            if (locked || id === selectedId) return;
            if (canExit) onExitAdvisor(id);
            else onSelect(id);
          }}
          triggerButton={
            <button
              className={styles.loop}
              type="button"
              value={selectedId}
              title={`${t("loop.selectorTitle")} · ${name}`}
              aria-label={t("loop.selectorAria")}
              aria-description={name}
              aria-expanded={open && !locked}
              aria-haspopup="listbox"
              onClick={isMobile ? () => setOpen((value) => !value) : undefined}
              disabled={locked}
            >
              <ModeIcon mode={selected ?? DEFAULT_LOOP_MODE} size={16} />
              <span>{name}</span>
              <ChevronDown size={14} aria-hidden="true" />
            </button>
          }
        />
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
    </>
  );
}
