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
  const admission =
    "          if (normalizedResult.clear) clearSubmittedInput(snapshot);";
  const direct =
    "          return submitInputWithAcceptance(function (onAccepted) {";
  const anchors = [
    admission,
    direct,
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
  // Direct submits bypass acceptance cleanup so later edits stay intact.
  return source
    .replace(
      admission,
      `          snapshot.onDirectSubmit = normalizedResult.onDirectSubmit;
${admission}`,
    )
    .replace(
      direct,
      `          if (snapshot.onDirectSubmit) {
            if (snapshot.submitScope !== senderOptions?.getSubmitScope?.()) return;
            clearSubmittedInput(snapshot);
            snapshot.onDirectSubmit();
            return props.onSubmit(data);
          }
${direct}`,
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
      `    var sameVisit = snapshot.submitScope === senderOptions?.getSubmitScope?.();
    var restored = snapshot.draftEpoch === draftRef.current.epoch &&
      snapshot.originalContent === draftRef.current.text &&
      snapshot.mentionsRevision === mentionControllerRef.current.getRevision();
    if (sameVisit && (cleanup.clearContent || restored)) {
      senderOptions?.onDraftConsumed?.(snapshot.originalContent);`,
    )
    .replace(submit, "  var submitPreparedInput = useCallback(")
    .replace(
      keyDown,
      `  var pendingSubmissions = useRef(new Set());
  var handleSubmit = useCallback(async function () {
    var key = JSON.stringify([
      senderOptions?.getSubmitScope?.(),
      draftRef.current.epoch,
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
  name: "qwenpaw-chat-submit-guard-v5",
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
