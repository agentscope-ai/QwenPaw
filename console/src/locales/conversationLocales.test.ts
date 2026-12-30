import { createInstance } from "i18next";
import { expect, it } from "vitest";
import { loadLocale, localeLoaders } from "../i18n";
import en from "./en.json";

function labelPaths(prefix: string, group: object): string[] {
  return Object.entries(group).flatMap(([key, value]) => {
    const path = `${prefix}.${key}`;
    return typeof value === "string" ? [path] : labelPaths(path, value);
  });
}

const paths = [
  "inbox.appOwnedSession",
  "inbox.sessionAmbiguous",
  "chat.userNavigation",
  "chat.previousUser",
  "chat.nextUser",
  "chat.emptyUserPreview",
  "chat.olderUserIndex",
  "chat.retryUserIndex",
  "chat.loadingUserIndex",
  "chat.cancelLocate",
  "chat.userNotLocated",
  "chat.rateLimitSwitched",
  "modelSelector.switchFailed",
  "chat.referenceCurrentDirectory",
  "chat.messageReferences",
  "chat.copyIncomplete",
  "chat.copyHistoryFailed",
  "chat.forkResultUnknown",
  "chat.executionNotices",
  "chat.modelFallbackNotice",
  "chat.mediaOmittedNotice",
  "chat.reloadSettings",
  "chat.modelUnconfirmed",
  "chat.modelSettings",
  "chat.backendAgentSettingsHint",
  "chat.advisorAgentScope",
  "chat.loopUnknown",
  "chat.refreshLoop",
  "modelSelector.loadFailed",
  "modelSelector.partialLoadFailed",
  "modelSelector.selectModel",
  "chat.chooseModel",
  "common.back",
  "chat.resetModel",
  "chat.approvalServerDefault",
  "chat.policyUnconfirmed",
  "chat.approvalPreferenceSaveFailed",
  "chat.contextLimitShort",
  "chat.usageInput",
  "chat.usageOutput",
  "chat.turnUsagePopover.cacheNotReported",
  "chat.pluginActionFailed",
  "chat.scrollableFormula",
  "chat.scrollableTable",
  "chat.referenceInvalid",
  "chat.referencePreviewFailed",
  "chat.referenceDetails",
  "chat.referenceTarget",
  "chat.agentLoading",
  "chat.pluginSubmission.notReady",
  "chat.pluginSubmission.staleConversation",
  ...labelPaths("chat.executionIssue", en.chat.executionIssue),
  "chat.receiptCleanupFailed",
  "chat.executionUnconfirmed",
  "terminal.title",
  "terminal.loadFailed",
  "chat.rateLimitHit",
  "chat.creationUnconfirmed",
  "chat.reconnectingExecution",
  "chat.reconnect",
  "chat.loadMore",
  "chat.loadNewer",
  "chat.historyRelocate",
  "chat.historyUnavailable",
  "chat.historyReload",
  "chat.instructionStatusUnavailable",
  "chat.checkInstructionStatus",
  "agent.loadFailed",
  "chat.composerLoading",
  "chat.commandCatalogFailed",
  "chat.contextCommandRejected",
  "chat.conversationNotFound",
  ...labelPaths("chat.steer", en.chat.steer),
  "chat.commands.plan.description",

  ...labelPaths("chat.approvals", en.chat.approvals),
  ...labelPaths("conversationViewer", en.conversationViewer),
  ...labelPaths("chat.backgroundTasks", en.chat.backgroundTasks).filter(
    (path) => !path.startsWith("chat.backgroundTasks.unassigned_"),
  ),
  "chat.executionTurn",
  "chat.rateLimitUnavailable",
  "chat.referencePasteEmpty",
  "chat.referencePasteText",
  "chat.referencePreviewed",
  "chat.referenceUnchecked",
  "chat.usageEstimated",
  "chat.queue.add",
  "chat.queue.readFailed",
  ...labelPaths("tool.control.row", en.tool.control.row),
  ...labelPaths("tool.control.bgQueue", en.tool.control.bgQueue),
  "chat.versionHost",
  "chat.versionNext",
  "chat.versionLegacy",
  "chat.switchLegacy",
  "chat.switchNext",
  "chat.versionDiscardTitle",
  "chat.versionDiscardDescription",
  "chat.versionDiscardPossibleAttachments",
  "chat.versionUnsavedFiles",
  "chat.versionAbandon",
  "chat.versionAbandonDescription",
  "chat.versionNotSaved",
  "chat.versionMountFailed",
  "chat.versionSwitch.running",
  "chat.versionSwitch.unresolved-submission",
  "chat.versionSwitch.uploading",
  "chat.versionSwitch.recording",
  "chat.versionSwitch.editing-attachment",
  "chat.versionSwitch.composing",
  "chat.versionSwitch.session-transition",
  "chat.versionSwitch.busy",
  "chat.versionSwitch.status-unavailable",
  "chat.versionSwitch.content-changed",
  "chat.send",
  "chat.stop",
  "chat.messages",
  "chat.messageActions",
  "chat.backToLatest",
  "chat.conversationTools",
  "chat.userDirectory",
  "chat.suggestions",
  "chat.dismissSuggestions",
  "chat.suggestionState.loading",
  "chat.suggestionState.empty",
  "chat.suggestionState.error",
  "chat.composer.tools",
  "chat.composer.recallFailed",
  "chat.composer.stopUnconfirmed",
  "chat.composer.stopDetails",
  "chat.executionProcess",
  "chat.executionStepFailed",
  "chat.executionElapsed",
  "chat.executionReasoning",
  "chat.executionTool",
  "chat.executionTiming.server",
  "chat.executionTiming.local",
  "chat.executionTiming.observed",
  "chat.executionTiming.observing",
  "chat.executionTiming.minutesSeconds",
  "chat.toolStatus.running",
  "chat.toolStatus.completed",
  "chat.toolStatus.failed",
  "chat.toolStatus.interrupted",
  "chat.toolStatus.unknown",
  "chat.toolInput",
  "chat.toolOutput",
  "chat.toolInputMissing",
  "chat.toolOutputMissing",
  "chat.executionTurnCanceled",
  "chat.executionTurnFailed",
  ...labelPaths("chat.attachments", en.chat.attachments),
  ...labelPaths("chat.speech", en.chat.speech),
  "common.remove",
  "common.more",
];

function placeholders(locale: unknown, path: string) {
  const value = path
    .split(".")
    .reduce<unknown>(
      (current, key) =>
        current && typeof current === "object"
          ? (current as Record<string, unknown>)[key]
          : undefined,
      locale,
    );
  expect(value, path).toEqual(expect.stringMatching(/\S/));
  return (
    String(value)
      .match(/{{[^}]+}}/g)
      ?.sort() ?? []
  );
}

it.each(Object.keys(localeLoaders))(
  "provides %s message, tool and composer labels without fallback",
  async (language) => {
    const locale = await loadLocale(language);
    const translator = createInstance();
    await translator.init({
      lng: language,
      fallbackLng: false,
      resources: { [language]: { translation: locale } },
    });
    for (const key of [
      "chat.backgroundTasks.unassigned",
      "chat.fileReference.codeSnippet",
    ]) {
      for (const count of [1, 2, 5]) {
        const label = translator.t(key, { count });
        expect(label, key).toContain(String(count));
        expect(label, key).not.toContain("{{");
      }
    }
    for (const path of paths) {
      expect(placeholders(locale, path), path).toEqual(placeholders(en, path));
    }
  },
);

it.each([
  ["ru", ["строка", "строки", "строк", "строк", "строка"]],
  ["pt-BR", ["linha", "linhas", "linhas", "linhas", "linhas"]],
] as const)(
  "inflects code reference line counts in %s",
  async (language, endings) => {
    const translator = createInstance();
    await translator.init({
      lng: language,
      fallbackLng: false,
      resources: { [language]: { translation: await loadLocale(language) } },
    });
    [1, 2, 5, 11, 21].forEach((count, index) => {
      const label = translator.t("chat.fileReference.codeSnippet", { count });
      expect(label.endsWith(`${count} ${endings[index]}`), label).toBe(true);
    });
  },
);
