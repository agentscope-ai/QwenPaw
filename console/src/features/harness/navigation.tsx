import { Link, useLocation } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { useAgentStore } from "@/stores/agentStore";
import { getDraftStorageKey } from "@/pages/Chat/chatInputDraft";

export const harnessMarketPath =
  "/market?tab=plugins&view=official&category=harness";

export function HarnessReturnLink({
  candidate,
  fromConnection = false,
}: {
  candidate?: string;
  fromConnection?: boolean;
}) {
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
          candidate && !stale && state?.focusInstalledHarness !== false
            ? { fromAgent, fromDraft, focusHarness: candidate, fromConnection }
            : null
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
