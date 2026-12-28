import { resolve } from "node:path";
import type { PluginBuild } from "esbuild";
import { describe, expect, it } from "vitest";
import {
  chatSubmitGuardOptimizer,
  chatSubmitGuardPlugin,
} from "./chat-submit-guard-plugin";

const sdkInputPath = resolve(
  process.cwd(),
  "node_modules/@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/Chat/Input/index.js",
);

function optimizedSource() {
  const setup = chatSubmitGuardOptimizer.setup;
  if (typeof setup !== "function") {
    throw new Error(
      "The composer guard optimizer must register an onLoad hook.",
    );
  }
  let handler: unknown;
  setup({
    onLoad: (_options, callback) => {
      handler = callback;
    },
  } as unknown as PluginBuild);
  if (typeof handler !== "function") {
    throw new Error("The composer guard optimizer did not register its hook.");
  }
  return (handler as (args: { path: string }) => { contents: string } | null)({
    path: sdkInputPath,
  })?.contents;
}

describe("chat composer SDK submit guard", () => {
  it.each([
    ["Vite", () => chatSubmitGuardPlugin.load],
    ["optimizer", optimizedSource],
  ])("guards repeated drafts in the %s transform", async (_name, load) => {
    const transform = load();
    const source =
      typeof transform === "function"
        ? await transform.call({} as never, sdkInputPath, { ssr: false })
        : transform;

    expect(source).toContain("var submitPreparedInput = useCallback(");
    expect(source).toContain("var pendingSubmissions = useRef(new Set());");
    expect(source).toContain("senderOptions?.getSubmitScope?.(),");
    expect(source).toContain("originalContent: getContent(),");
    expect(source).toContain("draftRef.current.epoch += 1");
    expect(source).toContain(
      "senderOptions?.onDraftConsumed?.(snapshot.originalContent, snapshot.submitScope)",
    );
    expect(source).toContain("snapshot.pending = attempt.pending =");
    expect(source).toContain(
      "if (snapshot.pending) return snapshot.pending.accept()",
    );
    expect(source).toContain("attempt.pending?.rollback()");
    expect(
      source?.toString().match(/prepareSubmissionData\(attempt\)/g),
    ).toHaveLength(2);
    expect(source).toContain("if (pending.has(key)) return;");
    expect(source).toContain("pending.delete(key);");
  });
});
