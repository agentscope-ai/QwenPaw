import { useEffect, useRef, useState } from "react";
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
  if (current < 0) return;
  let next: number;
  switch (event.key) {
    case "ArrowDown":
      next = (current + 1) % choices.length;
      break;
    case "ArrowUp":
      next = (current + choices.length - 1) % choices.length;
      break;
    case "Home":
      next = 0;
      break;
    case "End":
      next = choices.length - 1;
      break;
    default:
      return;
  }
  event.preventDefault();
  event.stopPropagation();
  choices[next].focus();
}

export function SessionBackendChoices({
  catalog,
  selected,
  agentDefault,
  agentName,
  disabled,
  saving,
  onSelect,
  onOpenPluginMarket,
  focusHarness,
  fromConnection,
  onConfigure,
  lockReason,
}: {
  catalog: HarnessBackendDescriptor[];
  selected: string | null;
  agentDefault: string;
  agentName?: string;
  disabled: boolean;
  saving: boolean;
  onSelect: (backend: string | null) => void;
  onOpenPluginMarket?: () => void;
  focusHarness?: string;
  fromConnection?: boolean;
  onConfigure?: (id: string) => void;
  lockReason?: string;
}) {
  const { t } = useTranslation();
  const effective = selected ?? agentDefault;
  const defaultRow = catalog.find((row) => row.id === agentDefault);
  const effectiveRow = catalog.find((row) => row.id === effective);
  const [requested, setRequested] = useState<string | null>();
  const rail = useRef<HTMLDivElement>(null);
  const focused = useRef<string>();
  const candidate = fromConnection
    ? catalog.find(
        (row) =>
          row.id === focusHarness &&
          row.id !== "qwenpaw" &&
          row.status === "available",
      )
    : undefined;
  const [needsSetup, setNeedsSetup] = useState<string>();
  useEffect(() => {
    setNeedsSetup(undefined);
    if (!candidate) return;
    let probe: AbortController;
    const check = () => {
      probe?.abort();
      const controller = new AbortController();
      probe = controller;
      // An omitted settings body probes the actual agent overrides for this chat.
      harnessApi.status(candidate.id, undefined, controller.signal).then(
        (status) => {
          if (!controller.signal.aborted) {
            const missing =
              !status.installed ||
              (!status.error &&
                (status.requires_authentication ??
                  candidate.capabilities.authentication) &&
                !status.authenticated);
            setNeedsSetup(missing ? candidate.id : undefined);
          }
        },
        () => {
          if (!controller.signal.aborted) setNeedsSetup(undefined);
        },
      );
    };
    check();
    window.addEventListener("focus", check);
    return () => {
      probe?.abort();
      window.removeEventListener("focus", check);
    };
  }, [candidate]);
  useEffect(() => {
    if (!focusHarness || focused.current === focusHarness) return;
    const item = Array.from(
      rail.current?.querySelectorAll("button") ?? [],
    ).find((button) => button.dataset.harness === focusHarness);
    if (item) {
      item.focus();
      focused.current = focusHarness;
    }
  }, [focusHarness, catalog]);
  const multiple =
    catalog.filter((row) => row.status === "available").length > 1;
  function choose(id: string | null) {
    if (disabled || saving) return;
    setRequested(id);
    onSelect(id);
  }
  return (
    <>
      <div className={styles.rail}>
        <div className={styles.caption}>Harness</div>
        <div
          ref={rail}
          className={styles.choices}
          role="group"
          aria-label="Harness"
          onKeyDown={navigateChoices}
        >
          {catalog.map((row) => (
            <button
              type="button"
              key={row.id}
              data-harness={row.id}
              aria-pressed={effective === row.id}
              aria-disabled={
                disabled ||
                saving ||
                row.status !== "available" ||
                needsSetup === row.id
              }
              onClick={() => {
                if (row.status === "available" && needsSetup !== row.id)
                  choose(row.id);
              }}
            >
              <HarnessIcon id={row.id} />
              <span>
                {row.label}
                {multiple &&
                  selected === null &&
                  row.id === agentDefault &&
                  agentName && (
                    <small>
                      {t("harnessSettings.followingAgent", { name: agentName })}
                    </small>
                  )}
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
            (saving
              ? t("common.saving")
              : requested === selected
              ? t("harnessSettings.nextTurn", {
                  name: effectiveRow?.label ?? effective,
                })
              : selected !== null
              ? t("harnessSettings.chatOnly")
              : multiple && !agentName
              ? t("agent.backend.followAgent", {
                  name: defaultRow?.label ?? agentDefault,
                })
              : null)}
        </span>
        {selected !== null && (
          <button
            type="button"
            aria-disabled={
              disabled || saving || defaultRow?.status !== "available"
            }
            onClick={() => {
              if (defaultRow?.status === "available") choose(null);
            }}
          >
            {t("harnessSettings.restore", {
              name: defaultRow?.label ?? agentDefault,
            })}
          </button>
        )}
      </div>
    </>
  );
}
