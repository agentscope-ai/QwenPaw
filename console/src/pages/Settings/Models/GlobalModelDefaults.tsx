import { useState } from "react";
import { MessagesSquare, Workflow } from "lucide-react";
import ui from "./Directory.module.less";
import { useTranslation } from "react-i18next";
import { ModelChoice } from "../../Chat/ModelSelector/ModelChoice";
import { modelSlotLabel } from "../../Chat/ModelSelector/modelSelectorModels";
import { providerApi } from "@/api/modules/provider";
import type {
  ActiveModelsInfo,
  ModelSlotConfig,
  ModelType,
  ProviderInfo,
} from "@/api/types";
import { useAppMessage } from "@/hooks/useAppMessage";

export function GlobalModelDefaults({
  activeModels,
  providers,
  onSaved,
}: {
  activeModels: ActiveModelsInfo | null;
  providers: ProviderInfo[];
  onSaved: () => Promise<void>;
}) {
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const [saving, setSaving] = useState(false);
  const save = async (type: ModelType, slot: ModelSlotConfig | null) => {
    setSaving(true);
    try {
      await providerApi.setActiveLlm({
        scope: "global",
        model_type: type,
        provider_id: slot?.provider_id ?? null,
        model: slot?.model ?? null,
      });
      await onSaved();
    } catch (error) {
      message.error(String(error));
    } finally {
      setSaving(false);
    }
  };
  return (
    <section aria-label={t("models.defaultModels")}>
      <h2>{t("models.defaultModels")}</h2>
      <div className={ui.defaults}>
        {(["chat", "decision"] as const).map((type) => {
          const slot = activeModels?.default_models?.[type];
          const label = t(
            type === "chat"
              ? "models.defaultChatModel"
              : "models.defaultDecisionModel",
          );
          const source = providers.find((p) => p.id === slot?.provider_id);
          const Icon = type === "chat" ? MessagesSquare : Workflow;
          return (
            <div key={type} className={ui.slot}>
              <span className={ui.symbol}>
                <Icon size={18} />
              </span>
              <div>
                {label}
                {source && (
                  <small>{source.provider_group_name || source.name}</small>
                )}
              </div>{" "}
              <ModelChoice
                ariaLabel={label}
                modelType={type}
                value={slot}
                label={
                  (source ? slot?.model : modelSlotLabel(providers, slot)) ??
                  t("models.notSet")
                }
                disabled={saving || !activeModels}
                onChange={(value) => void save(type, value)}
                resetOption={
                  type === "decision" && slot
                    ? {
                        label: t("common.clear"),
                        onReset: () => void save(type, null),
                      }
                    : undefined
                }
              />
            </div>
          );
        })}
      </div>
    </section>
  );
}
