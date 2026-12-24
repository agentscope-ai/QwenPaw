import { afterEach, describe, expect, it } from "vitest";
import { sessionSwitch, useSessionSwitchStore } from "./sessionSwitchStore";

const owner = { agentId: "agent-a", generation: 1 };
const begin = (targetId = "b") =>
  sessionSwitch.begin({
    owner,
    sourcePath: "/chat/a",
    targetId,
    targetName: targetId,
    controller: new AbortController(),
  });

afterEach(() => sessionSwitch.cancel());

describe("侧栏切换意图", () => {
  it("同步限制提交，并在预加载结束后继续等待 SDK 接管", () => {
    const intent = begin();
    expect(sessionSwitch.canSubmit()).toBe(false);
    sessionSwitch.handoff(intent.requestId, "canonical-b");
    intent.controller.abort();
    expect(sessionSwitch.canSubmit()).toBe(false);
    expect(useSessionSwitchStore.getState().intent?.targetId).toBe(
      "canonical-b",
    );
    sessionSwitch.complete(intent.requestId);
    expect(sessionSwitch.canSubmit()).toBe(true);
  });

  it("改选后旧请求不能更新目标或清除新意图", () => {
    const b = begin();
    const c = begin("c");
    expect(b.controller.signal.aborted).toBe(true);
    sessionSwitch.handoff(b.requestId, "late-b");
    sessionSwitch.complete(b.requestId);
    sessionSwitch.cancel(b.requestId);
    expect(useSessionSwitchStore.getState().intent).toBe(c);
  });

  it("取消回原会话也不恢复切换前的挂起提交", () => {
    const admission = useSessionSwitchStore.getState().version;
    const b = begin();
    sessionSwitch.cancel(b.requestId);
    expect(sessionSwitch.canSubmit()).toBe(true);
    expect(sessionSwitch.canSubmit(admission)).toBe(false);
    expect(b.controller.signal.aborted).toBe(true);
  });
});
