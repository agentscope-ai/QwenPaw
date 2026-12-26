import { ChevronDown, LoaderCircle, MessageCircleQuestion } from "lucide-react";
import { Tooltip } from "antd";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { LoopModePanel, ModeIcon } from "./LoopModePanel";

import {
  DEFAULT_LOOP_MODE,
  fetchAvailableLoopModes,
  selectLoopModeAfterExit,
  useLoopStore,
} from "../../stores/loopStore";
import { advisorModeApi } from "../../api/modules/advisorMode";
import { ADVISOR_LOOP_MODE_ID } from "../../constants/loopMode";
import { useIsMobile } from "../../hooks/useIsMobile";
import { resolveLoopModeName } from "../../utils/loopModeDescription";
import { AdvisorSetupPopover } from "./AdvisorSetupPopover";
import styles from "./index.module.less";

interface LoopModeSelectorProps {
  className?: string;
  compact?: boolean;
  chatId?: string | null;
  agentId?: string | null;
}

interface SelectorScope {
  chatId?: string | null;
  agentId?: string | null;
  version: number;
}

export function LoopModeSelector({
  className,
  compact = false,
  chatId,
  agentId,
}: LoopModeSelectorProps = {}) {
  const { t, i18n } = useTranslation();
  const lang = i18n.language || "en";

  const isMobile = useIsMobile();
  const [open, setOpen] = useState(false);
  // Opens by itself right after Advisor is picked. The chat header's
  // Advisor pill opens its own copy of the panel.
  const [advisorSetupOpen, setAdvisorSetupOpen] = useState(false);
  const [switchingScope, setSwitchingScope] = useState<SelectorScope | null>(
    null,
  );
  const [switchErrorScope, setSwitchErrorScope] =
    useState<SelectorScope | null>(null);
  const exitScopeVersion = useRef(0);
  useEffect(
    () => () => {
      exitScopeVersion.current += 1;
    },
    [chatId, agentId],
  );
  // Returning to the same chat must not revive an earlier pending request.
  const isCurrentScope = (scope: SelectorScope | null) =>
    scope !== null &&
    scope.chatId === chatId &&
    scope.agentId === agentId &&
    scope.version === exitScopeVersion.current;
  const switching = isCurrentScope(switchingScope);
  const switchError = isCurrentScope(switchErrorScope);
  const availableModes = useLoopStore((state) => state.availableModes);
  const selectedModeId = useLoopStore((state) => state.selectedModeId);
  const sessionState = useLoopStore((state) => state.sessionState);
  const activeMode = useLoopStore((state) => state.activeMode);
  const catalogLoading = useLoopStore((state) => state.catalogLoading);
  const catalogError = useLoopStore((state) => state.catalogError);
  const setSelectedMode = useLoopStore((state) => state.setSelectedMode);

  const canSwitchAdvisor =
    sessionState === "awaiting_user" &&
    activeMode?.id === ADVISOR_LOOP_MODE_ID &&
    Boolean(chatId);
  const selectedMode = canSwitchAdvisor
    ? activeMode
    : availableModes.find((mode) => mode.id === selectedModeId) ??
      DEFAULT_LOOP_MODE;
  if (sessionState !== "idle" && activeMode && !canSwitchAdvisor) {
    const modeName = resolveLoopModeName(activeMode, t, lang);
    const tooltip =
      activeMode.source === "custom"
        ? t("loop.activeCustomDescription")
        : t("loop.activePersistentDescription");
    return (
      <Tooltip title={tooltip}>
        <div
          className={[styles.activeMode, className].filter(Boolean).join(" ")}
          aria-label={`${modeName} ${t(`loop.${sessionState}`)}`}
          aria-live="polite"
          data-state={sessionState}
        >
          {sessionState === "starting" && (
            <LoaderCircle className={styles.spin} size={14} />
          )}
          {sessionState === "running" && <ModeIcon mode={activeMode} />}
          {sessionState === "awaiting_user" && (
            <MessageCircleQuestion size={14} />
          )}
          {!compact && (
            <>
              <span data-composer-collapse-content>{modeName}</span>
              <span
                className={styles.activeState}
                data-composer-collapse-content
              >
                {t(`loop.${sessionState}`)}
              </span>
            </>
          )}
        </div>
      </Tooltip>
    );
  }

  const triggerButton = (
    <button
      aria-expanded={open}
      aria-haspopup="listbox"
      aria-label={t("loop.selectorAria")}
      className={[styles.modeTrigger, className].filter(Boolean).join(" ")}
      disabled={switching || (catalogLoading && availableModes.length === 0)}
      title={compact ? resolveLoopModeName(selectedMode, t, lang) : undefined}
      onClick={isMobile ? () => setOpen((current) => !current) : undefined}
      type="button"
    >
      {catalogLoading ? (
        <LoaderCircle className={styles.spin} size={14} />
      ) : (
        <ModeIcon mode={selectedMode} />
      )}
      {!compact && (
        <>
          <span data-composer-collapse-content>
            {resolveLoopModeName(selectedMode, t, lang)}
          </span>
          {canSwitchAdvisor && (
            <span className={styles.activeState} data-composer-collapse-content>
              {t("loop.awaiting_user")}
            </span>
          )}
          <ChevronDown data-composer-collapse-content size={13} />
        </>
      )}
    </button>
  );

  const advisorSetup =
    selectedMode.id === ADVISOR_LOOP_MODE_ID ? (
      <AdvisorSetupPopover
        open={advisorSetupOpen}
        onOpenChange={setAdvisorSetupOpen}
      />
    ) : null;

  return (
    <>
      <LoopModePanel
        availableModes={availableModes}
        selectedId={selectedMode.id}
        open={open}
        setOpen={setOpen}
        switching={switching}
        catalogError={Boolean(catalogError)}
        switchError={switchError}
        onRetry={() => void fetchAvailableLoopModes()}
        triggerButton={triggerButton}
        isMobile={isMobile}
        onSelect={async (mode) => {
          if (canSwitchAdvisor && mode.id !== activeMode?.id) {
            const requestVersion = exitScopeVersion.current;
            const requestScope = {
              chatId,
              agentId,
              version: requestVersion,
            };
            setSwitchingScope(requestScope);
            setSwitchErrorScope(null);
            try {
              await advisorModeApi.exitSession(chatId!);
              if (exitScopeVersion.current !== requestVersion) return;
              selectLoopModeAfterExit(mode.id);
              setOpen(false);
            } catch {
              if (exitScopeVersion.current === requestVersion) {
                setSwitchErrorScope(requestScope);
              }
            } finally {
              if (exitScopeVersion.current === requestVersion) {
                setSwitchingScope(null);
              }
            }
            return;
          }
          setSelectedMode(mode.id);
          setOpen(false);
          if (mode.id === ADVISOR_LOOP_MODE_ID) {
            setAdvisorSetupOpen(true);
          }
        }}
      />
      {advisorSetup}
    </>
  );
}
