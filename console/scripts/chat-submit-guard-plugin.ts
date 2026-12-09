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
  if (!source.includes(submit) || !source.includes(keyDown)) {
    throw new Error(
      "Recheck the QwenPaw composer submit guard against the SDK.",
    );
  }

  // The SDK clears the draft on acceptance, leaving the same input available
  // to click again during session creation and before the first response.
  return source
    .replace(submit, "  var submitPreparedInput = useCallback(")
    .replace(
      keyDown,
      `  var pendingSubmissions = useRef(new Set());
  var handleSubmit = useCallback(async function () {
    var key = JSON.stringify([
      senderOptions?.getSubmitScope?.(),
      contentRevisionRef.current,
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
  }, [getFileList, senderOptions, submitPreparedInput]);
${keyDown}`,
    );
}

export const chatSubmitGuardPlugin: Plugin = {
  // Vite uses the plugin name in its dependency optimizer cache key.
  name: "qwenpaw-chat-submit-guard-v2",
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
