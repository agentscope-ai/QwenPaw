import { useState, type ReactNode } from "react";
import { Bot, ChevronDown } from "lucide-react";
import { useTranslation } from "react-i18next";

import { AdvisorSetupPanel } from "@/components/LoopInput/AdvisorSetupPopover";
import { HarnessIcon } from "@/features/harness/HarnessIcon";
import {
  useSessionThinking,
  type SessionThinkingScope,
} from "@/features/thinking/SessionThinking";
import styles from "@/features/thinking/thinking.module.less";
import {
  useBackendModelSettings,
  type BackendModelSettings,
} from "../components/BackendModelSelector";
import harnessStyles from "../components/BackendModelSelector.module.less";
import { getActiveSenderTextarea } from "../utils";
import { AdvisorPairLabel } from "./AdvisorModelsPill";
import pairStyles from "./AdvisorModelsPill.module.less";
import { ModelPickerPopover } from "./ModelPickerPopover";

interface Props extends SessionThinkingScope {
  backendChoices?: ReactNode;
  backendLabel?: string;
  locked?: boolean;
  externalBackend?: BackendModelSettings;
  advisor?: boolean;
}

export function SessionModelPicker({
  backendChoices,
  backendLabel,
  locked,
  externalBackend,
  advisor = false,
  ...scope
}: Props) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const isNative = !externalBackend && !advisor;
  const native = useSessionThinking(scope, isNative);
  const hasExternalModels = externalBackend?.capabilities?.model_selection;
  const external = useBackendModelSettings(
    hasExternalModels ? { ...externalBackend, backendLabel } : undefined,
    open,
  );
  const harnessId = externalBackend?.backendId ?? "qwenpaw";
  const fullModel = externalBackend ? external.label : native.label;
  const modelLabel =
    harnessId === "codex" && /^gpt[- ]\d/i.test(fullModel)
      ? fullModel
          .slice(4)
          .replace(
            /-([a-z])/gi,
            (_, letter: string) => " " + letter.toUpperCase(),
          )
      : fullModel;
  const effort = external.effort;
  const effortLabel =
    effort === "xhigh"
      ? "Extra High"
      : effort && effort[0].toUpperCase() + effort.slice(1);
  const title = backendChoices
    ? t("harnessSettings.chooseForChat", { name: backendLabel ?? "QwenPaw" })
    : advisor
    ? t("loop.advisorSetup.title")
    : externalBackend
    ? external.label
    : t("thinkingControl.title");
  const selection = [
    backendLabel ?? harnessId,
    advisor && !externalBackend ? undefined : fullModel,
    effortLabel,
  ]
    .filter(Boolean)
    .join(" · ");
  const content = isNative ? (
    native.panel
  ) : advisor && !externalBackend ? (
    <AdvisorSetupPanel open={open} onClose={() => changeOpen(false)} />
  ) : hasExternalModels ? (
    external.panel
  ) : (
    <p>{t("agent.backend.reasoningModelDefault")}</p>
  );

  function changeOpen(next: boolean) {
    setOpen(next);
    if (isNative) native.onOpenChange(next);
  }

  return (
    <ModelPickerPopover
      open={open}
      onOpenChange={changeOpen}
      picker={Boolean(backendChoices) || (isNative && native.showPicker)}
      withHarness={Boolean(backendChoices)}
      content={
        backendChoices ? (
          <div className={harnessStyles.layout}>
            {backendChoices}
            <fieldset className={harnessStyles.details} disabled={locked}>
              {content}
            </fieldset>
            <button
              type="button"
              className={harnessStyles.done}
              onClick={() => {
                changeOpen(false);
                getActiveSenderTextarea()?.focus({ preventScroll: true });
              }}
            >
              {t("common.done")}
            </button>
          </div>
        ) : (
          content
        )
      }
    >
      <button
        type="button"
        className={[
          styles.trigger,
          backendChoices && styles.switchableTrigger,
          advisor && !externalBackend && pairStyles.pair,
        ]
          .filter(Boolean)
          .join(" ")}
        aria-expanded={open}
        aria-label={title}
        aria-description={selection}
        title={selection}
        aria-haspopup="dialog"
        data-testid={
          advisor && !externalBackend ? "advisor-models-pill" : undefined
        }
      >
        {advisor && !externalBackend && !backendChoices ? (
          <Bot size={16} />
        ) : (
          <HarnessIcon id={harnessId} />
        )}
        <span className={styles.selection} data-composer-collapse-content>
          {backendChoices && backendLabel && backendLabel !== modelLabel && (
            <strong>{backendLabel} · </strong>
          )}
          {advisor && !externalBackend ? <AdvisorPairLabel /> : modelLabel}
          {effortLabel && <small> {effortLabel}</small>}
        </span>
        {isNative && native.indicator && (
          <span data-composer-collapse-content>{native.indicator}</span>
        )}
        <ChevronDown data-composer-collapse-content size={12} />
      </button>
    </ModelPickerPopover>
  );
}
