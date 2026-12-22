import { Link, useLocation } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { useAgentStore } from "@/stores/agentStore";
import { getDraftStorageKey } from "@/pages/Chat/chatInputDraft";

export const harnessMarketPath =
  "/market?tab=plugins&view=official&category=harness";
export const installedPluginPath = (pluginId: string) =>
  `/market?tab=plugins&plugin=${encodeURIComponent(pluginId)}`;
export const harnessSettingsPath = (harness: string) =>
  `/settings/harness?harness=${encodeURIComponent(harness)}`;

export function HarnessReturnLink({
  setupHarness,
}: {
  setupHarness?: string;
} = {}) {
  const { t } = useTranslation();
  const { state } = useLocation();
  const { fromChat, fromAgent, fromDraft } = state ?? {};
  if (typeof fromChat !== "string" || !/^\/chat(?:[/?]|$)/.test(fromChat))
    return state?.fromHarnessSettings ? (
      <Link to="/settings/harness">{t("harnessSettings.returnSettings")}</Link>
    ) : null;

  const pending = /^\/chat(?:\/new)?\/?(?:\?|$)/.test(fromChat);
  const stale =
    pending && fromDraft && fromDraft !== getDraftStorageKey(fromAgent);
  return (
    <>
      {stale && <span role="status">{t("harnessSettings.draftChanged")}</span>}
      <Link
        to={fromChat}
        state={
          setupHarness && !stale ? { fromAgent, fromDraft, setupHarness } : null
        }
        onClick={() => {
          if (
            typeof fromAgent === "string" &&
            fromAgent !== useAgentStore.getState().selectedAgent
          )
            useAgentStore.getState().setSelectedAgent(fromAgent);
        }}
      >
        {t(stale ? "nav.chat" : "agent.backend.returnToChat")}
      </Link>
    </>
  );
}
