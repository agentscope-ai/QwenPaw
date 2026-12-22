import { useEffect, useState } from "react";
import type { KeyboardEvent } from "react";
import { Check, Plus } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { HarnessBackendDescriptor } from "@/plugins/harnesses";
import { harnessApi } from "@/api/modules/harness";
import { HarnessIcon } from "@/features/harness/HarnessIcon";
import styles from "./BackendModelSelector.module.less";

/** Browsing a list with arrows moves focus. Enter or Space commits a choice. */
export function navigateChoices(event: KeyboardEvent<HTMLElement>) {
  if (event.target instanceof HTMLInputElement) return;
  const choices = Array.from(
    event.currentTarget.querySelectorAll<HTMLButtonElement>(
      "button:not(:disabled)",
    ),
  );
  const current = choices.indexOf(event.target as HTMLButtonElement);
  const targets: Record<string, number> = {
    ArrowDown: (current + 1) % choices.length,
    ArrowUp: (current + choices.length - 1) % choices.length,
    Home: 0,
    End: choices.length - 1,
  };
  const next = targets[event.key];
  if (current < 0 || next === undefined) return;
  event.preventDefault();
  event.stopPropagation();
  choices[next].focus();
}

export function SessionBackendChoices({
  catalog,
  selected,
  agentDefault,
  existingChat,
  disabled,
  saving,
  onSelect,
  onOpenPluginMarket,
  setupHarness,
  onConfigure,
  lockReason,
  permissionSummary,
  handoffNotice,
}: {
  catalog: HarnessBackendDescriptor[];
  selected: string | null;
  agentDefault: string;
  existingChat?: boolean;
  disabled: boolean;
  saving: boolean;
  onSelect: (backend: string | null) => void;
  onOpenPluginMarket?: () => void;
  setupHarness?: string;
  onConfigure?: (id: string) => void;
  lockReason?: string;
  permissionSummary?: string;
  handoffNotice?: string;
}) {
  const { t } = useTranslation();
  const effective = selected ?? agentDefault;
  const defaultRow = catalog.find((row) => row.id === agentDefault);
  const effectiveRow = catalog.find((row) => row.id === effective);
  const [requested, setRequested] = useState<string | null>();
  const candidate = catalog.find(
    (row) =>
      row.id === setupHarness &&
      row.id !== "qwenpaw" &&
      row.status === "available",
  );
  const [needsSetup, setNeedsSetup] = useState<string>();
  useEffect(() => {
    setNeedsSetup(undefined);
    if (!candidate) return;
    let probe = new AbortController();
    const check = async () => {
      probe.abort();
      probe = new AbortController();
      const { signal } = probe;
      // An omitted settings body probes the actual agent overrides for this chat.
      const status = await harnessApi
        .status(candidate.id, undefined, signal)
        .catch(() => undefined);
      if (signal.aborted) return;
      const missing =
        status &&
        (!status.installed ||
          (!status.error &&
            candidate.capabilities.authentication &&
            !status.authenticated));
      setNeedsSetup(missing ? candidate.id : undefined);
    };
    void check();
    window.addEventListener("focus", check);
    return () => {
      probe.abort();
      window.removeEventListener("focus", check);
    };
  }, [candidate]);
  function canChoose(row?: HarnessBackendDescriptor) {
    return (
      !disabled &&
      !saving &&
      row?.status === "available" &&
      needsSetup !== row.id &&
      (!existingChat ||
        row.id === effective ||
        row.id === "qwenpaw" ||
        !!row.capabilities.session_handoff)
    );
  }
  // An unavailable choice stays focusable, so its click has to be ignored.
  function choose(id: string | null, row?: HarnessBackendDescriptor) {
    if (!canChoose(row)) return;
    setRequested(id);
    onSelect(id);
  }
  return (
    <>
      <div className={styles.rail}>
        <div className={styles.caption}>Harness</div>
        <div
          className={styles.choices}
          role="group"
          aria-label="Harness"
          onKeyDown={navigateChoices}
        >
          {catalog.map((row) => (
            <button
              type="button"
              key={row.id}
              aria-pressed={effective === row.id}
              aria-disabled={!canChoose(row)}
              onClick={() => choose(row.id, row)}
            >
              <HarnessIcon id={row.id} />
              <span>
                <span className={styles.choiceLabel} title={row.label}>
                  {row.label}
                </span>
                {row.status !== "available" && (
                  <small>{t(`agent.backend.states.${row.status}`)}</small>
                )}
                {row.status === "available" &&
                  row.id !== "qwenpaw" &&
                  !row.capabilities.session_handoff && (
                    <small>{t("agent.backend.legacyHistory")}</small>
                  )}
              </span>
              {effective === row.id && <Check size={14} />}
            </button>
          ))}
          {!effectiveRow && (
            <span>
              {effective} · {t("agent.backend.states.missing")}
            </span>
          )}
        </div>
        {candidate && needsSetup === candidate.id && onConfigure && (
          <button
            type="button"
            className={styles.addChoice}
            onClick={() => onConfigure(candidate.id)}
          >
            {t("harnessSettings.continueSetup", { name: candidate.label })}
          </button>
        )}
        {onOpenPluginMarket && (
          <button
            className={styles.addChoice}
            onClick={onOpenPluginMarket}
            type="button"
          >
            <Plus size={15} />
            {t("harnessSettings.add")}
          </button>
        )}
      </div>
      <div className={styles.scope} aria-live="polite">
        <span>
          {lockReason ||
            handoffNotice ||
            (saving
              ? t("common.saving")
              : requested === selected
              ? t("harnessSettings.nextTurn", {
                  name: effectiveRow?.label ?? effective,
                })
              : selected !== null
              ? t("harnessSettings.chatOnly")
              : null)}
          {!lockReason && !saving && (
            <span className={styles.permission}>
              {t("harnessSettings.switchScope")}
            </span>
          )}
          {!lockReason && !saving && effective !== "qwenpaw" && (
            <span className={styles.permission}>
              {t("harnessSettings.loopNativeOnly")}
            </span>
          )}
          {!lockReason && !saving && permissionSummary && (
            <span className={styles.permission}>{permissionSummary}</span>
          )}
        </span>
        {selected !== null && (
          <button
            type="button"
            aria-disabled={!canChoose(defaultRow)}
            onClick={() => choose(null, defaultRow)}
          >
            {t(
              selected === agentDefault
                ? "harnessSettings.unpin"
                : "harnessSettings.restore",
              { name: defaultRow?.label ?? agentDefault },
            )}
          </button>
        )}
      </div>
    </>
  );
}
