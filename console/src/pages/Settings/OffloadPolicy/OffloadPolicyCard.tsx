import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Check, CircleAlert, Clock, Globe, Layers, Timer } from "lucide-react";
import InlineHelp from "@/components/InlineHelp";
import { PolicySelector } from "@/components/interaction/PolicySelector";
import { useAutoSave } from "@/hooks/useAutoSave";
import { toolCallsApi } from "../../../api/modules/toolCalls";
import styles from "./index.module.less";

export type OffloadPolicy = "keep_foreground" | "offload";
type SaveState =
  | "idle"
  | "waiting"
  | "saving"
  | "retrying"
  | "failed"
  | "saved";

export function OffloadPolicyCard() {
  const { t } = useTranslation();
  const [policy, setPolicy] = useState<OffloadPolicy>();
  const [attempt, setAttempt] = useState(0);
  const [readFailed, setReadFailed] = useState(false);
  const [status, setStatus] = useState<SaveState>("idle");
  const card = useRef<HTMLElement>(null);
  const retry = useRef<HTMLButtonElement>(null);
  const restoreFocus = useRef(false);
  const revision = useRef(0);
  const mounted = useRef(false);

  useLayoutEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const rememberFocus = () => {
    restoreFocus.current = document.activeElement === retry.current;
  };

  useEffect(() => {
    let active = true;
    toolCallsApi
      .getOffloadPolicy()
      .then(({ default_action: action }) => {
        if (!active) return;
        if (action !== "keep_foreground" && action !== "offload") {
          setReadFailed(true);
          return;
        }
        if (attempt) rememberFocus();
        setPolicy(action);
      })
      .catch(() => {
        if (active) setReadFailed(true);
      });
    return () => {
      active = false;
    };
  }, [attempt]);

  useLayoutEffect(() => {
    if (restoreFocus.current) {
      restoreFocus.current = false;
      card.current
        ?.querySelector<HTMLInputElement>("input:checked")
        ?.focus({ preventScroll: true });
    }
  }, [policy, status]);

  useEffect(() => {
    if (status !== "saved") return;
    const timer = setTimeout(() => setStatus("idle"), 2400);
    return () => clearTimeout(timer);
  }, [status]);

  const { schedule, flush } = useAutoSave(async () => {
    if (!policy) return false;
    const current = revision.current;
    setStatus((previous) => (previous === "failed" ? "retrying" : "saving"));
    try {
      await toolCallsApi.setOffloadPolicy(policy);
    } catch (error) {
      // After navigation the shared hook owns the retry notification.
      if (!mounted.current) throw error;
      if (current === revision.current) setStatus("failed");
      return false;
    }
    if (current === revision.current) {
      rememberFocus();
      setStatus("saved");
    }
  });

  function select(value: OffloadPolicy) {
    if (value === policy) return;
    revision.current++;
    setPolicy(value);
    setStatus("waiting");
    schedule();
  }

  const failed = status === "failed";
  const Icon = failed ? CircleAlert : status === "saved" ? Check : Timer;
  const feedback = {
    idle: t("agentConfig.offloadPolicy.automatic"),
    waiting: t("agentConfig.offloadPolicy.waiting"),
    saving: t("common.saving"),
    retrying: t("common.saving"),
    failed: t("agentConfig.offloadPolicy.saveFailed"),
    saved: t("agentConfig.offloadPolicy.saved"),
  };

  return (
    <section ref={card} className={styles.card}>
      <h2>
        {t("agentConfig.offloadPolicy.deadline")}
        <InlineHelp subject={t("agentConfig.offloadPolicy.title")}>
          {t("agentConfig.offloadPolicy.alertMessage")}
        </InlineHelp>
      </h2>
      <p className={styles.scope}>
        <Globe size={15} aria-hidden />
        <span>{t("agentConfig.offloadPolicy.scope")}</span>
      </p>
      {!policy ? (
        <div className={styles.row} data-error={readFailed}>
          <span role="status">
            {readFailed && <CircleAlert size={16} aria-hidden />}
            {readFailed
              ? t("agentConfig.offloadPolicy.readFailed")
              : t("common.loading")}
          </span>
          {(readFailed || attempt > 0) && (
            <button
              type="button"
              ref={retry}
              aria-disabled={!readFailed}
              onClick={() => {
                if (!readFailed) return;
                setReadFailed(false);
                setAttempt(attempt + 1);
              }}
            >
              {t("agentConfig.offloadPolicy.reload")}
            </button>
          )}
        </div>
      ) : (
        <>
          <PolicySelector<OffloadPolicy>
            value={policy}
            onChange={select}
            label={t("agentConfig.offloadPolicy.title")}
            options={[
              {
                value: "keep_foreground",
                label: t("agentConfig.offloadPolicy.keepForeground"),
                description: t("agentConfig.offloadPolicy.keepForegroundDesc"),
                icon: <Clock size={18} />,
              },
              {
                value: "offload",
                label: t("agentConfig.offloadPolicy.offload"),
                description: t("agentConfig.offloadPolicy.offloadDesc"),
                icon: <Layers size={18} />,
              },
            ]}
          />
          <footer className={styles.row} data-error={failed}>
            <span role="status">
              <Icon size={16} aria-hidden />
              {feedback[status]}
            </span>
            {(failed || status === "retrying") && (
              <button
                type="button"
                ref={retry}
                aria-disabled={!failed}
                onClick={() => {
                  if (failed) void flush();
                }}
              >
                {t("common.retry")}
              </button>
            )}
          </footer>
        </>
      )}
    </section>
  );
}
