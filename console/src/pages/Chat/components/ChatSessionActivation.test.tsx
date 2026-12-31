import { act, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ChatSessionActivation } from "./ChatSessionActivation";
import { ChatSessionTransition } from "./ChatSessionTransition";
import { createSdkSessionAdapter } from "../sdkSessionAdapter";
import { sessionSwitch } from "../../../stores/sessionSwitchStore";

const sdk = vi.hoisted(() => ({ current: "a", ownerActive: true }));
vi.mock("@agentscope-ai/chat", () => ({
  useChatAnywhereSessionsState: () => ({ currentSessionId: sdk.current }),
}));
vi.mock("../sessionApi", () => ({
  default: {
    isActiveOwner: () => sdk.ownerActive,
    getEffectiveSessionId: (id: string) => id.replace("alias-", ""),
  },
}));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, args?: { name: string }) => args?.name ?? key,
  }),
}));
afterEach(() => {
  sessionSwitch.cancel();
  sdk.current = "a";
  sdk.ownerActive = true;
});

it("预加载完成且目标已缓存，仍须等 SDK 接管规范化后的同一目标", async () => {
  const target = { id: "b", name: "B", messages: [] };
  const adapter = createSdkSessionAdapter({
    getSession: async (id) => ({ ...target, id }),
    getSessionList: async () => [],
    updateSession: async () => [],
    removeSession: async () => [],
    createSession: async () => [],
  });
  await adapter.api.getSession("a");
  const sdkRef = {
    current: { messages: { setSessionMessages: vi.fn() } },
  } as never;
  const ui = (id: string) => (
    <>
      <ChatSessionActivation sessionId={id} sdkRef={sdkRef} adapter={adapter} />
      <ChatSessionTransition sessionId={id} adapter={adapter}>
        <div>Existing input</div>
      </ChatSessionTransition>
    </>
  );
  const view = render(ui("a"));
  let intent!: ReturnType<typeof sessionSwitch.begin>;
  act(() => {
    intent = sessionSwitch.begin({
      owner: { agentId: "agent", generation: 1 },
      sourcePath: "/chat/a",
      targetId: "b",
      targetName: "Target B",
      controller: new AbortController(),
    });
  });
  expect(screen.getByRole("status")).toHaveTextContent("Target B");
  expect(screen.getByText("Existing input").parentElement!.inert).toBe(true);
  act(() => {
    sessionSwitch.handoff(intent.requestId, "b");
    intent.controller.abort();
  });
  view.rerender(ui("b"));
  await act(async () => {
    await adapter.api.getSession("b");
  });
  expect(sessionSwitch.canSubmit()).toBe(false);
  sdk.current = "alias-b";
  view.rerender(ui("b"));
  expect(sessionSwitch.canSubmit()).toBe(true);
  expect(screen.getByText("Existing input").parentElement!.inert).toBe(false);
});

it("失败目标仍保持提交限制，不把预加载失败误显示为旧会话失败", async () => {
  const adapter = createSdkSessionAdapter({
    getSession: async () => {
      throw new Error("offline");
    },
    getSessionList: async () => [],
    updateSession: async () => [],
    removeSession: async () => [],
    createSession: async () => [],
  });
  const intent = sessionSwitch.begin({
    owner: { agentId: "agent", generation: 1 },
    sourcePath: "/chat/a",
    targetId: "b",
    targetName: "Target B",
    controller: new AbortController(),
  });
  sessionSwitch.handoff(intent.requestId, "b");
  sdk.current = "b";
  render(
    <ChatSessionTransition sessionId="b" adapter={adapter} onRetry={vi.fn()}>
      <div>Input</div>
    </ChatSessionTransition>,
  );
  await act(async () => {
    await adapter.api.getSession("b").catch(() => undefined);
  });
  expect(screen.getByRole("alert")).toHaveTextContent("chat.historyLoadFailed");
  expect(sessionSwitch.canSubmit()).toBe(false);
});
