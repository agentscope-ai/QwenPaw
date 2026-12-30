import { readFileSync } from "node:fs";
import type { Plugin as OptimizerPlugin } from "esbuild";
import type { Plugin } from "vite";

const sdkInputPath =
  /[\\/]@agentscope-ai[\\/]chat[\\/]lib[\\/]AgentScopeRuntimeWebUI[\\/]core[\\/]Chat[\\/]Input[\\/]index\.js$/;

function loadSdkSubmitGuard(id: string) {
  if (!sdkInputPath.test(id)) return;
  const source = readFileSync(id, "utf8");
  const submit = "  var handleSubmit = useCallback(";
  const keyDown = "  var handleKeyDownCapture = useCallback(";
  const revision = "  var contentRevisionRef = useRef(0);";
  const change = "    contentRevisionRef.current += 1;";
  // Suggestions change the sender value without a DOM input event.
  const onChange = "onChange: longTextUploadController.handleContentChange,";
  const snapshot = "          snapshot = {";
  const clear = "    if (cleanup.clearContent) {";
  const anchors = [
    submit,
    keyDown,
    revision,
    change,
    onChange,
    snapshot,
    clear,
  ];
  if (anchors.some((anchor) => source.split(anchor).length !== 2)) {
    throw new Error(
      "Recheck the QwenPaw composer submit guard against the SDK.",
    );
  }

  // Edits followed by undo change the SDK revision. Track the latest raw
  // value synchronously, and give a cleared composer a fresh identity so
  // retyping the same message starts a distinct draft.
  return source
    .replace(
      revision,
      `${revision}
  var draftRef = useRef({ epoch: 0, text: '' });`,
    )
    .replace(
      change,
      `${change}
    if (nextContent === '') draftRef.current.epoch += 1;
    draftRef.current.text = nextContent;`,
    )
    .replace(
      onChange,
      `onChange: function (value, event) {
          longTextUploadController.handleContentChange(value, event);
          if (!event) senderOptions?.onDraftChange?.(value);
        },`,
    )
    .replace(
      snapshot,
      `${snapshot}
            submitScope: senderOptions?.getSubmitScope?.(),
            draftEpoch: draftRef.current.epoch,
            originalContent: getContent(),`,
    )
    .replace(
      clear,
      `    var currentScope = senderOptions?.getSubmitScope?.();
    var sameVisit = snapshot.submitScope?.visit === currentScope?.visit;
    var sameDraft = snapshot.submitScope?.draftId
      ? snapshot.submitScope.draftId === currentScope?.draftId &&
        snapshot.submitScope.storageKey === currentScope.storageKey
      : sameVisit && snapshot.draftEpoch === draftRef.current.epoch;
    var clearDraft = (sameVisit && cleanup.clearContent) ||
      (sameDraft && snapshot.originalContent === draftRef.current.text &&
        snapshot.mentionsRevision === mentionControllerRef.current.getRevision());
    if (!sameVisit || clearDraft) {
      senderOptions?.onDraftConsumed?.(snapshot.originalContent, snapshot.submitScope);
    }
    if (!sameVisit && !clearDraft) return;
    if (clearDraft) {`,
    )
    .replace(submit, "  var submitPreparedInput = useCallback(")
    .replace(
      keyDown,
      `  var pendingSubmissions = useRef(new Set());
  var handleSubmit = useCallback(async function () {
    var scope = senderOptions?.getSubmitScope?.();
    var key = JSON.stringify([
      scope?.draftId ?? [scope?.visit, draftRef.current.epoch],
      getContent(),
      mentionControllerRef.current.getRevision(),
      getFileList().map(function (file) { return file.uid; })
    ]);
    var pending = pendingSubmissions.current;
    if (pending.has(key)) return;
    pending.add(key);
    try {
      await submitPreparedInput();
    } finally {
      pending.delete(key);
    }
  }, [getContent, getFileList, senderOptions, submitPreparedInput]);
${keyDown}`,
    );
}

export const chatSubmitGuardPlugin: Plugin = {
  // Vite uses the plugin name in its dependency optimizer cache key.
  name: "qwenpaw-chat-submit-guard-v6",
  enforce: "pre",
  load: loadSdkSubmitGuard,
};

export const chatSubmitGuardOptimizer: OptimizerPlugin = {
  name: chatSubmitGuardPlugin.name,
  setup(build) {
    build.onLoad({ filter: sdkInputPath }, ({ path }) => ({
      contents: loadSdkSubmitGuard(path),
    }));
  },
};
