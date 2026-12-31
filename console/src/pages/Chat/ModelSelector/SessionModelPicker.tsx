import { useState, type ReactNode } from "react";
import { AlertTriangle, Bot, ChevronDown } from "lucide-react";
import { useTranslation } from "react-i18next";

import { AdvisorSetupPanel } from "@/components/LoopInput/AdvisorSetupPopover";
import { HarnessIcon } from "@/features/harness/HarnessIcon";
import { compactModelLabel } from "@/features/harness/modelCatalog";
import { useHandoffTarget } from "../handoffContext";
import {
  useSessionThinking,
  type SessionThinkingScope,
} from "@/features/thinking/SessionThinking";
import styles from "@/features/thinking/thinking.module.less";
import {
  useBackendModelSettings,
  type BackendModelSettings,
} from "./useBackendModelSettings";
import harnessStyles from "./SessionModelPicker.module.less";
import { getActiveSenderTextarea } from "../utils";
import { useAdvisorPairLabel } from "./AdvisorModelsPill";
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
  // Advisor and external backends exclude each other: Advisor runs natively.
  const isNative = !externalBackend && !advisor;
  const native = useSessionThinking(scope, isNative);
  const warning = isNative && native.warning;
  const advisorPair = useAdvisorPairLabel(advisor);
  const hasExternalModels = externalBackend?.capabilities?.model_selection;
  const external = useBackendModelSettings(
    hasExternalModels ? { ...externalBackend, disabled: locked } : undefined,
    open,
  );
  const harnessId = externalBackend?.backendId ?? "qwenpaw";
  const fullModel = externalBackend ? external.label : native.label;
  const modelLabel = compactModelLabel(harnessId, fullModel);
  useHandoffTarget(
    harnessId,
    advisor || warning || fullModel === t("modelSelector.selectModel")
      ? ""
      : modelLabel,
  );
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
  const selection = advisor
    ? `${t("loop.advisorSetup.pairTooltip")}: ${advisorPair}`
    : [fullModel, effortLabel].filter(Boolean).join(" · ");
  const content = isNative ? (
    native.popover.content
  ) : advisor ? (
    <AdvisorSetupPanel open={open} onOpenChange={changeOpen} />
  ) : hasExternalModels ? (
    external.panel
  ) : (
    <p>{t("agent.backend.reasoningModelDefault")}</p>
  );

  function changeOpen(next: boolean) {
    setOpen(next);
    if (isNative) native.popover.onOpenChange(next);
  }

  return (
    <ModelPickerPopover
      open={open}
      onOpenChange={changeOpen}
      picker={Boolean(backendChoices) || (isNative && native.popover.picker)}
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
          warning && styles.triggerWarning,
          advisor && pairStyles.pair,
        ]
          .filter(Boolean)
          .join(" ")}
        aria-expanded={open}
        aria-label={title}
        aria-description={warning || selection}
        title={warning || selection}
        aria-haspopup="dialog"
        data-testid={advisor ? "advisor-models-pill" : undefined}
      >
        {warning ? (
          <AlertTriangle size={16} aria-hidden="true" />
        ) : advisor && !backendChoices ? (
          <Bot size={16} />
        ) : (
          <HarnessIcon id={harnessId} />
        )}
        <span className={styles.selection} data-composer-collapse-content>
          {advisor ? advisorPair : modelLabel}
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
