import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { VoiceCall, type VoiceCallOptions } from "./voiceCall";
import { capabilities, fakeBrowser, fakeHost } from "./testFakes";

let browser: ReturnType<typeof fakeBrowser>;
let fetch: ReturnType<typeof fakeHost>["fetch"];
beforeEach(() => {
  browser = fakeBrowser();
  const api = fakeHost();
  fetch = api.fetch;
  vi.stubGlobal("QwenPaw", api);
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

function dial(options: Partial<VoiceCallOptions> = {}) {
  const onHistoryChanged = vi.fn();
  const call = new VoiceCall({
    agentId: "agent",
    chat: () => "chat",
    capabilities,
    approvalLevel: "STRICT",
    onHistoryChanged,
    ...options,
  });
  return { call, onHistoryChanged };
}

async function connected(options?: Partial<VoiceCallOptions>) {
  const result = dial(options);
  await vi.waitFor(() => expect(browser.sockets).toHaveLength(1));
  const [socket] = browser.sockets;
  socket.open();
  socket.receive({ type: "ready" });
  return { ...result, socket };
}

it("authenticates in the first frame and sends audio only when ready", async () => {
  const { socket, call } = await connected();
  const [path, init] = fetch.mock.calls[0];
  expect(path).toBe("/realtime-voice/sessions");
  expect(JSON.parse(init!.body as string)).toEqual({
    chat_id: "chat",
    provider_id: "openai",
    model: "gpt-live-1.2",
  });
  expect(socket.url.href).toBe(
    "wss://example.test/api/realtime-voice/sessions/s1/stream",
  );
  browser.speak();
  browser.speak();
  expect(socket.json()).toEqual([
    { type: "auth", token: "single-use" },
    { type: "session.settings", approval_level: "STRICT" },
  ]);
  const audio = socket.sent.filter((data) => typeof data !== "string");
  expect(audio.length).toBeGreaterThan(0);
  call.setApprovalLevel("AUTO");
  expect(socket.json().at(-1).approval_level).toBe("AUTO");
});

it("mutes at a boundary that the host can see", async () => {
  const { call, socket } = await connected();
  call.toggleMute();
  const sent = socket.sent.length;
  browser.speak();
  expect(browser.track.enabled).toBe(false);
  expect(socket.sent).toHaveLength(sent);
  expect(socket.json().at(-1)).toEqual({ type: "input.discard" });
  call.toggleMute();
  expect(browser.track.enabled).toBe(true);
});

it("shows the latest words and stops a segment on request", async () => {
  const { call, socket } = await connected();
  socket.receive(
    { type: "input.final", text: "How much is left?" },
    { type: "output.start", id: "a" },
    { type: "output.transcript", id: "a", text: "350 GB" },
    new ArrayBuffer(480),
  );
  expect(call.state).toMatchObject({
    phase: "live",
    speaking: true,
    user: "How much is left?",
    assistant: "350 GB",
  });
  call.stopSpeaking();
  expect(call.state.speaking).toBe(false);
  expect(socket.json().slice(-2)).toEqual([
    { type: "output.done", id: "a", played: "none" },
    { type: "interrupt" },
  ]);
});

it("answers only the proposal on screen", async () => {
  const { call, socket } = await connected();
  const sent = socket.sent.length;
  call.answer("confirm");
  expect(socket.sent).toHaveLength(sent);
  socket.receive({ type: "proposal", command_id: "1", text: "Delete it" });
  expect(call.state.proposal?.text).toBe("Delete it");
  socket.receive({ type: "proposal.closed" });
  expect(call.state.proposal).toBeUndefined();
  socket.receive({ type: "proposal", command_id: "2", text: "Keep it" });
  call.answer("confirm");
  call.answer("confirm");
  expect(socket.json().slice(2)).toEqual([
    { type: "confirm", command_id: "2" },
  ]);
});

it("hangs up locally at once and refreshes after the host has stored", async () => {
  const { call, socket, onHistoryChanged } = await connected();
  socket.receive({ type: "output.start", id: "a" });
  call.hangup();
  expect(browser.track.stop).toHaveBeenCalled();
  browser.contexts.forEach((ctx) => expect(ctx.close).toHaveBeenCalled());
  expect(socket.json().slice(-2)).toEqual([
    { type: "output.done", id: "a", played: "none" },
    { type: "stop" },
  ]);
  expect(onHistoryChanged).not.toHaveBeenCalled();
  socket.close();
  expect(onHistoryChanged).toHaveBeenCalledExactlyOnceWith("chat");
  expect(call.state.phase).toBe("ended");
});

it("reports a lost connection, device or slow upload once", async () => {
  const { call, socket } = await connected();
  socket.bufferedAmount = 64_000;
  browser.speak();
  expect(call.state).toMatchObject({ phase: "failed", failure: "closed" });
  browser.track.onended?.();
  socket.close();
  expect(call.state.failure).toBe("closed");
  expect(browser.track.stop).toHaveBeenCalledOnce();
});

it.each(["microphone", "chat", "session"])(
  "names a failed %s",
  async (failure) => {
    const chat = async () => {
      if (failure === "chat") throw new Error("offline");
      return "chat";
    };
    if (failure === "microphone")
      browser.getUserMedia.mockRejectedValue(new Error("denied"));
    if (failure === "session")
      fetch.mockResolvedValue(new Response(null, { status: 409 }));
    const { call } = dial({ chat });
    await vi.waitFor(() => expect(call.state.phase).toBe("failed"));
    expect(call.state.failure).toBe(failure);
    expect(browser.sockets).toHaveLength(0);
  },
);

it("releases the microphone when the user leaves while connecting", async () => {
  const aborted = new DOMException("Chat changed", "AbortError");
  const { call } = dial({ chat: () => Promise.reject(aborted) });
  await vi.waitFor(() => expect(call.state.phase).toBe("ended"));
  expect(browser.track.stop).toHaveBeenCalled();
  const second = dial().call;
  second.hangup();
  await vi.waitFor(() => expect(browser.track.stop).toHaveBeenCalledTimes(2));
  expect(browser.sockets).toHaveLength(0);
});

it("gives up on a host that never gets ready", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  const { call } = dial();
  await vi.waitFor(() => expect(browser.sockets).toHaveLength(1));
  vi.advanceTimersByTime(20_000);
  expect(call.state.failure).toBe("session");
});
