import { useEffect, useMemo, useState } from "react";
import type { KeyboardEvent } from "react";
import { Check, Plus } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { HarnessBackendDescriptor } from "@/plugins/harnesses";
import { harnessApi } from "@/api/modules/harness";
import { HarnessIcon } from "@/features/harness/HarnessIcon";
import type { HarnessChoice } from "@/features/session-settings/sessionBackend";
import styles from "./SessionModelPicker.module.less";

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
  catalog: entries,
  selected: effective,
  existingChat,
  disabled,
  saving,
  preview,
  onSelect,
  onOpenPluginMarket,
  setupHarness,
  onConfigure,
  lockReason,
}: {
  catalog: HarnessBackendDescriptor[];
  selected: string;
  existingChat?: boolean;
  disabled: boolean;
  saving: boolean;
  preview?: (target: string) => Promise<HarnessChoice>;
  onSelect: (backend: string, choice?: HarnessChoice) => void;
  onOpenPluginMarket?: () => void;
  setupHarness?: string;
  onConfigure?: (id: string) => void;
  lockReason?: string;
}) {
  const { t } = useTranslation();
  const catalog = useMemo(
    () => entries.filter((row) => !row.settings_only),
    [entries],
  );
  const effectiveRow = catalog.find((row) => row.id === effective);
  const candidate = catalog.find(
    (row) =>
      row.id === setupHarness &&
      row.id !== "qwenpaw" &&
      row.status === "available",
  );
  const [needsSetup, setNeedsSetup] = useState<string>();
  // Keep the snapshot from when the picker opened for validation on save.
  const [plans, setPlans] = useState<Record<string, HarnessChoice | null>>({});
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    if (!preview) return;
    let active = true;
    setPlans({});
    for (const row of catalog) {
      if (
        row.id === effective ||
        row.status !== "available" ||
        (existingChat &&
          row.id !== "qwenpaw" &&
          !row.capabilities.session_handoff)
      )
        continue;
      void preview(row.id)
        .catch(() => null)
        .then((plan) => {
          if (active) setPlans((prev) => ({ ...prev, [row.id]: plan }));
        });
    }
    return () => {
      active = false;
    };
  }, [catalog, effective, existingChat, preview, retry]);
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
        .status(candidate.id, signal)
        .catch(() => undefined);
      if (signal.aborted) return;
      const missing =
        status &&
        (!status.installed ||
          (!status.error &&
            (status.requires_authentication ??
              candidate.capabilities.authentication) &&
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
  function canChoose(row: HarnessBackendDescriptor) {
    return (
      !disabled &&
      !saving &&
      row.status === "available" &&
      needsSetup !== row.id &&
      (!preview || row.id === effective || plans[row.id] !== undefined) &&
      (!existingChat ||
        row.id === effective ||
        row.id === "qwenpaw" ||
        !!row.capabilities.session_handoff)
    );
  }
  // An unavailable choice stays focusable, so its click has to be ignored.
  function choose(row: HarnessBackendDescriptor) {
    if (!canChoose(row)) return;
    if (!preview || row.id === effective) return onSelect(row.id);
    const plan = plans[row.id];
    if (!plan) return setRetry((n) => n + 1);
    onSelect(row.id, plan);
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
              onClick={() => choose(row)}
            >
              <HarnessIcon id={row.id} />
              <span>
                <span className={styles.choiceLabel} title={row.label}>
                  {row.label}
                </span>
                {plans[row.id] === null && <small>{t("common.retry")}</small>}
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
        {onConfigure &&
          entries
            .filter((row) => row.settings_only && row.status === "available")
            .map((manager) => (
              <button
                key={manager.id}
                type="button"
                className={styles.addChoice}
                onClick={() => onConfigure(manager.id)}
              >
                <Plus size={15} />
                {t("harnessSettings.manageInstances", { name: manager.label })}
              </button>
            ))}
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
        {lockReason || (saving && t("common.saving"))}
      </div>
    </>
  );
}
