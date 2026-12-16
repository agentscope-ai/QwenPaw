import { createActivityGate } from "../../conversation-host/activityGate";
import { describe, expect, it, vi } from "vitest";
import { createConversationLoop } from "./loop";
import type { LoopModeInfo } from "../../../stores/loopStore";
import { request } from "../../../api/request";
vi.mock("../../../api/request", () => ({ request: vi.fn() }));
const goal: LoopModeInfo = {
  id: "goal",
  name: "Goal",
  slash_command: "goal",
  description: "goal",
  source: "plugin",
};
const advisor: LoopModeInfo = {
  ...goal,
  id: "advisor",
  slash_command: "advisor",
};
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

describe("visit-owned loop modes", () => {
  it.each([
    ["hello", "/goal hello"],
    ["/goal hello", "/goal hello"],
    ["  /GOAL hello", "  /GOAL hello"],
    ["/", "/"],
    ["  / notes", "  / notes"],
    ["/clear", "/clear"],
    ["/new", "/new"],
    ["/compact preserve decisions", "/compact preserve decisions"],
    ["/skills", "/skills"],
  ])(
    "prepares %s without duplicating or overriding a command",
    (text, expected) => {
      const owner = createConversationLoop("A");
      owner.setModes([goal]);
      expect(owner.select("goal")).toBe(true);
      const submission = owner.begin(text);
      expect(submission.text).toBe(expected);
      submission.settle("rejected");
      expect(owner.getSnapshot()).toMatchObject({
        state: "idle",
        selectedId: "goal",
      });
      owner.dispose();
    },
  );

  it("does not mark the selected mode as started for a literal slash", () => {
    const owner = createConversationLoop("A");
    owner.setModes([goal]);
    owner.select("goal");
    const submission = owner.begin("/");
    expect(owner.getSnapshot().state).toBe("idle");
    submission.settle("accepted");
    expect(owner.getSnapshot().active).toBeUndefined();
    owner.dispose();
  });

  it("keeps malformed status unknown until the next valid refresh", async () => {
    const read = vi
      .fn()
      .mockResolvedValueOnce({ state: "unexpected", mode: goal })
      .mockResolvedValueOnce({ state: "running", mode: { id: "bad" } })
      .mockResolvedValueOnce({ state: "idle", mode: null });
    const owner = createConversationLoop("A", read);
    owner.setChat("chat");
    for (let i = 0; i < 2; i++) {
      await owner.refresh();
      expect(owner.getSnapshot().state).toBe("unknown");
      expect(owner.getSnapshot().error).toBeInstanceOf(Error);
    }
    await owner.refresh();
    expect(owner.getSnapshot()).toMatchObject({
      state: "idle",
      error: undefined,
    });
    owner.dispose();
  });

  it("keeps an in-flight selection through draft creation, and freezes it against later changes", () => {
    const owner = createConversationLoop("A");
    owner.setModes([goal, advisor]);
    owner.select("goal");
    const submission = owner.begin("hello");
    owner.setChat("canonical");
    expect(owner.select("advisor")).toBe(false);
    expect(() => owner.begin("second")).toThrow("pending");
    submission.settle("accepted");
    expect(owner.getSnapshot()).toMatchObject({
      state: "running",
      active: goal,
      selectedId: "default",
    });
    submission.settle("rejected");
    expect(owner.getSnapshot().state).toBe("running");
    owner.dispose();
  });

  it("continues a persistent active mode without starting it again", async () => {
    const read = vi
      .fn()
      .mockResolvedValue({ state: "awaiting_user", mode: goal });
    const owner = createConversationLoop("A", read);
    owner.setChat("chat");
    await owner.refresh();
    expect(owner.select("default")).toBe(false);
    const submission = owner.begin("continue");
    expect(submission.text).toBe("continue");
    expect(owner.getSnapshot()).toMatchObject({
      state: "starting",
      active: goal,
    });
    submission.settle("rejected");
    expect(owner.getSnapshot().state).toBe("awaiting_user");
    owner.dispose();
  });

  it("drops old status after a submission begins and does not equate an unknown receipt with idle", async () => {
    const status = deferred<{ state: "idle"; mode: null }>();
    const read = vi
      .fn<(chatId: string, signal: AbortSignal) => typeof status.promise>()
      .mockReturnValue(status.promise);
    const owner = createConversationLoop("A", read);
    owner.setChat("chat");
    const pending = owner.refresh();
    const signal = read.mock.calls[0][1];
    const submission = owner.begin("/goal hello");
    submission.settle("unknown");
    status.resolve({ state: "idle", mode: null });
    await pending;
    expect(signal.aborted).toBe(true);
    expect(owner.getSnapshot().state).toBe("unknown");
    owner.dispose();
  });

  it.each(["refresh", "reselect", "switch", "dispose"])(
    "keeps late receipt cleanup scoped after %s",
    async (action) => {
      const owner = createConversationLoop("A", async () => ({
        state: "idle",
        mode: null,
      }));
      owner.setChat("chat");
      owner.setModes([goal]);
      await owner.refresh();
      owner.select("goal");
      const send = owner.begin("question");
      send.settle("unknown");
      await owner.refresh();
      expect(owner.getSnapshot().selectedId).toBe("goal");
      if (action === "reselect") expect(owner.select("goal")).toBe(true);
      if (action === "switch") owner.setChat("another");
      if (action === "dispose") owner.dispose();
      send.confirmReceipt();
      expect(owner.getSnapshot().selectedId).toBe(
        action === "refresh" ? "default" : "goal",
      );
      owner.dispose();
    },
  );

  it("uses canonical chat plus explicit agent, and ignores disposed reads", async () => {
    const pending = deferred<unknown>();
    vi.mocked(request).mockReturnValue(pending.promise);
    const owner = createConversationLoop("A");
    owner.setChat("canonical/id");
    const reading = owner.refresh();
    expect(request).toHaveBeenCalledWith(
      "/loops/status?chat_id=canonical%2Fid",
      expect.objectContaining({
        headers: { "X-Agent-Id": "A" },
        signal: expect.any(AbortSignal),
      }),
    );
    const listener = vi.fn();
    owner.subscribe(listener);
    owner.dispose();
    pending.resolve({ state: "running", mode: goal });
    await reading;
    expect(listener).not.toHaveBeenCalled();
  });

  it("does not inject a selected mode while status is unknown, and recovers after a successful read", async () => {
    const read = vi
      .fn()
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce({ state: "idle", mode: null });
    const owner = createConversationLoop("A", read);
    owner.setModes([goal]);
    owner.select("goal");
    owner.setChat("chat");
    await owner.refresh();
    expect(() => owner.begin("hello")).toThrow("not confirmed");
    await owner.refresh();
    expect(owner.begin("hello").text).toBe("/goal hello");
    owner.dispose();
  });
});

it("does not adopt status from the previous canonical chat", async () => {
  const previous = deferred<{ state: "running"; mode: LoopModeInfo }>();
  const read = vi
    .fn()
    .mockReturnValueOnce(previous.promise)
    .mockResolvedValueOnce({ state: "idle", mode: null });
  const owner = createConversationLoop("A", read);
  owner.setChat("old");
  const oldRead = owner.refresh();
  owner.setChat("new");
  await owner.refresh();
  previous.resolve({ state: "running", mode: goal });
  await oldRead;
  expect(owner.getSnapshot()).toMatchObject({
    state: "idle",
    active: undefined,
  });
  expect(read.mock.calls.map((call) => call[0])).toEqual(["old", "new"]);
  owner.dispose();
});

it("exits only an awaiting Advisor, holding the chat gate and selecting the next mode after acknowledgment", async () => {
  const exitResult = deferred<void>();
  const exit = vi.fn(() => exitResult.promise);
  const gate = createActivityGate();
  const owner = createConversationLoop(
    "A",
    vi.fn().mockResolvedValue({ state: "awaiting_user", mode: advisor }),
    { gate, exit },
  );
  owner.setModes([goal, advisor]);
  owner.setChat("canonical");
  await owner.refresh();
  const pending = owner.exitAdvisor("goal");
  expect(exit).toHaveBeenCalledWith("canonical");
  expect(gate.tryFreeze({ agentId: "A", chatId: "canonical" })).toBeNull();
  expect(() => owner.begin("text")).toThrow("pending");
  expect(await owner.exitAdvisor("default")).toBe(false);
  exitResult.resolve();
  expect(await pending).toBe(true);
  expect(owner.getSnapshot()).toMatchObject({
    state: "idle",
    selectedId: "goal",
    switching: false,
    active: undefined,
  });
  expect(gate.getOperations({ agentId: "A", chatId: "canonical" })).toEqual([]);
  owner.dispose();
});

it("does not apply a late Advisor exit to a different chat and requires verification after failure", async () => {
  const result = deferred<void>();
  const exit = vi
    .fn()
    .mockReturnValueOnce(result.promise)
    .mockRejectedValueOnce(new Error("timeout"));
  const gate = createActivityGate();
  const owner = createConversationLoop(
    "A",
    vi.fn().mockResolvedValue({ state: "awaiting_user", mode: advisor }),
    { gate, exit },
  );
  owner.setModes([advisor]);
  owner.setChat("old");
  await owner.refresh();
  const pending = owner.exitAdvisor("default");
  owner.setChat("new");
  await owner.refresh();
  result.resolve();
  expect(await pending).toBe(false);
  expect(owner.getSnapshot()).toMatchObject({
    state: "awaiting_user",
    active: advisor,
  });
  expect(await owner.exitAdvisor("default")).toBe(false);
  expect(owner.getSnapshot()).toMatchObject({
    state: "unknown",
    active: advisor,
    switching: false,
  });
  expect(gate.getOperations({ agentId: "A", chatId: "old" })).toEqual([]);
  expect(gate.getOperations({ agentId: "A", chatId: "new" })).toEqual([]);
  owner.dispose();
});

it("uses the existing scoped exit endpoint and refuses to exit while frozen or running", async () => {
  vi.mocked(request).mockImplementation(async (_url, options) =>
    options?.method === "POST"
      ? undefined
      : { state: "awaiting_user", mode: advisor },
  );
  const gate = createActivityGate();
  const owner = createConversationLoop("explicit-agent", undefined, { gate });
  owner.setModes([advisor]);
  owner.setChat("canonical-chat");
  await owner.refresh();
  const permit = gate.tryFreeze({
    agentId: "explicit-agent",
    chatId: "canonical-chat",
  })!;
  expect(await owner.exitAdvisor("default")).toBe(false);
  permit.release();
  expect(await owner.exitAdvisor("default")).toBe(true);
  expect(request).toHaveBeenLastCalledWith("/advisor-mode/session/exit", {
    method: "POST",
    headers: { "X-Agent-Id": "explicit-agent" },
    body: JSON.stringify({ chat_id: "canonical-chat" }),
  });
  vi.mocked(request).mockResolvedValue({ state: "running", mode: advisor });
  await owner.refresh();
  const calls = vi.mocked(request).mock.calls.length;
  expect(await owner.exitAdvisor("default")).toBe(false);
  expect(request).toHaveBeenCalledTimes(calls);
  owner.dispose();
});
