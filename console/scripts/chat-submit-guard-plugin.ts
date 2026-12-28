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
  const editor =
    "  var attachmentsUploading = hasUploadingAttachments(fileList);";
  const before = "          return beforeSubmit(data);";
  const cleanup = "    var cleanup = getInputSubmissionCleanup(snapshot, {";
  const enqueue = "  var handleEnqueue = useCallback(";
  // The SDK compiles prepare, enqueue and submit as three async generators.
  // Pass one attempt through them, even if an early return skips dispatch.
  const generators = ["_callee", "_callee2", "_callee3"].map(
    (name) => `mark(function ${name}() {`,
  );
  const prepare = "return prepareSubmissionData();";
  const anchors = [
    ...generators,
    editor,
    before,
    cleanup,
    enqueue,
    submit,
    keyDown,
    revision,
    change,
    onChange,
    snapshot,
    clear,
  ];
  if (
    source.split(prepare).length !== 3 ||
    anchors.some((anchor) => source.split(anchor).length !== 2)
  ) {
    throw new Error(
      "Recheck the QwenPaw composer submit guard against the SDK.",
    );
  }

  // Edits followed by undo change the SDK revision. Track the latest raw
  // value synchronously, and give a cleared composer a fresh identity so
  // retyping the same message starts a distinct draft.
  const withAttempt = generators.reduce(
    (code, anchor) => code.replace(anchor, anchor.replace("()", "(attempt)")),
    `import { useLayoutEffect } from "react";\n${source}`,
  );
  return withAttempt
    .replaceAll(prepare, "return prepareSubmissionData(attempt);")
    .replace(
      editor,
      `${editor}
  var editorRef = senderOptions?.draftEditorRef;
  useLayoutEffect(function () {
    if (!editorRef) return;
    editorRef.current = {
      getContent: () => draftRef.current.text, setContent, getFileList, setFileList,
      revision: () => contentRevisionRef.current,
      mentionsRevision: () => mentionControllerRef.current.getRevision(),
      resetPrompt: longTextUploadController.resetPromptState
    };
    return function () { editorRef.current = null; };
  }, [editorRef, getContent, setContent, getFileList, setFileList,
      longTextUploadController.resetPromptState]);`,
    )
    .replace(
      before,
      `          return beforeSubmit(data, function () {
            snapshot.pending = attempt.pending = senderOptions?.beginPendingDraft?.(
              snapshot, data.fileList
            );
            return attempt.pending?.accept;
          });`,
    )
    .replace(
      cleanup,
      `    if (snapshot.pending) return snapshot.pending.accept();
${cleanup}`,
    )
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
    .replace(enqueue, "  var enqueuePreparedInput = useCallback(")
    .replace(submit, "  var submitPreparedInput = useCallback(")
    .replace(
      keyDown,
      `  var pendingSubmissions = useRef(new Set());
  var runSubmission = useCallback(async function (dispatch) {
    // ahooks getContent reflects the last render. Synchronous repeated clicks
    // must not send the previous render after we have cleared the editor.
    if (draftRef.current.text !== getContent()) return;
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
    var attempt = {};
    try {
      await dispatch(attempt);
    } finally {
      pending.delete(key);
      attempt.pending?.rollback();
    }
  }, [getContent, getFileList, senderOptions]);
  var handleSubmit = useCallback(
    () => runSubmission(submitPreparedInput), [runSubmission, submitPreparedInput]
  );
  var handleEnqueue = useCallback(
    () => runSubmission(enqueuePreparedInput), [runSubmission, enqueuePreparedInput]
  );
${keyDown}`,
    );
}

export const chatSubmitGuardPlugin: Plugin = {
  // Vite uses the plugin name in its dependency optimizer cache key.
  name: "qwenpaw-chat-submit-guard-v8",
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
