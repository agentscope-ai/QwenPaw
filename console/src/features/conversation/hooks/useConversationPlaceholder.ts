import { useMemo } from "react";
import { useTranslation } from "react-i18next";
import { useChatScalarSnapshot } from "../../../plugins/registry/useChatExtensions";
import { resolveLocalized } from "../../../plugins/registry/types";
import { auditStore } from "../../../plugins/registry/audit";

export function useConversationPlaceholder(): string | undefined {
  const { i18n } = useTranslation();
  const entry = useChatScalarSnapshot()["sender.placeholder"];
  return useMemo(() => {
    try {
      return resolveLocalized(entry?.value, i18n.language);
    } catch {
      auditStore.record({
        kind: "chat.error",
        field: "sender.placeholder",
        pluginId: entry!.pluginId,
        detail: "Placeholder localization failed",
        timestamp: Date.now(),
      });
      return undefined;
    }
  }, [entry, i18n.language]);
}
