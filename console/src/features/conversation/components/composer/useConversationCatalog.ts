import { useCallback, useMemo } from "react";
import type { ProviderInfo } from "../../../../api/types";
import i18n from "../../../../i18n";
import {
  useProviderCatalog,
  type ProviderCatalog,
} from "../../../../pages/Chat/ModelSelector/useEligibleProviders";

function validCatalog(list: ProviderInfo[]) {
  return (
    Array.isArray(list) &&
    list.every(
      (provider) =>
        typeof provider?.id === "string" &&
        provider.id.trim() &&
        typeof provider.name === "string" &&
        (provider.enabled === undefined ||
          typeof provider.enabled === "boolean") &&
        Array.isArray(provider.models) &&
        [
          provider.models,
          provider.extra_models,
          provider.discovered_models,
        ].every(
          (models) =>
            models === undefined ||
            (Array.isArray(models) &&
              models.every(
                (model) =>
                  typeof model?.id === "string" &&
                  model.id.trim() &&
                  typeof model.name === "string",
              )),
        ) &&
        (provider.hidden_model_ids === undefined ||
          Array.isArray(provider.hidden_model_ids)),
    )
  );
}

function checked(list: ProviderInfo[]) {
  if (!validCatalog(list)) throw new Error(i18n.t("modelSelector.loadFailed"));
  return list;
}

export function useConversationCatalog(): ProviderCatalog {
  const { providers, load, loadForPicker, setProviders } =
    useProviderCatalog(false);
  // The shared hook publishes its cache before its promise settles. Guard
  // both paths so a bad refresh cannot break rendering or supply a choice.
  const safeProviders = useMemo(
    () => (providers === null || validCatalog(providers) ? providers : []),
    [providers],
  );
  const read = useCallback(
    (refresh = false) => load(refresh).then(checked),
    [load],
  );
  const readPicker = useCallback(
    () => loadForPicker().then(checked),
    [loadForPicker],
  );
  return {
    providers: safeProviders,
    load: read,
    loadForPicker: readPicker,
    setProviders,
  };
}
