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

const audio = (socket: { sent: (string | ArrayBuffer)[] }) =>
  socket.sent.flatMap((data) =>
    typeof data === "string" ? [] : [[...new Int16Array(data)]],
  );

it("sends nothing from before a mute after it", async () => {
  const { call, socket } = await connected();
  browser.speak(480, 0.9); // half a frame
  const [old] = browser.nodes;
  call.toggleMute();
  call.toggleMute();
  browser.speak(960, 0.9, old); // was still queued at the mute
  browser.speak(1920, 0);
  expect(audio(socket)).toEqual([Array(480).fill(0)]);
  call.hangup();
  const sent = socket.sent.length;
  browser.speak(1920, 0.9);
  expect(socket.sent).toHaveLength(sent);
});

it("joins no audio across a pause of the browser", async () => {
  const { socket } = await connected();
  browser.speak(480, 0.9);
  const capture = browser.contexts[1]; // the first one plays
  capture.change("suspended");
  capture.change("running");
  browser.speak(1920, 0);
  expect(audio(socket)).toEqual([Array(480).fill(0)]);
});

it("controls the speaker and the microphone apart", async () => {
  const { call, socket } = await connected();
  socket.receive({ type: "output.start", id: "a" }, new ArrayBuffer(480));
  call.toggleMute();
  expect(call.state.speaking).toBe(true);
  expect(browser.sources[0].stop).not.toHaveBeenCalled();
  call.toggleMute();
  const listening = browser.nodes.length;
  browser.speak(960, 0.5);
  call.stopSpeaking();
  expect(browser.sources[0].stop).toHaveBeenCalledOnce();
  expect(browser.track.enabled).toBe(true);
  expect(browser.nodes).toHaveLength(listening);
  browser.speak(192, 0.5); // completes the frame, so nothing was dropped
  expect(audio(socket)).toHaveLength(1);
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

it("plays the next segment after the user stops playback", async () => {
  const { call, socket } = await connected();
  socket.receive(
    { type: "output.start", id: "a" },
    new ArrayBuffer(480),
    { type: "output.end", id: "a" },
  );
  call.stopSpeaking();
  expect(call.state.speaking).toBe(false);
  expect(socket.json().slice(-2)).toEqual([
    { type: "output.done", id: "a", played: "none" },
    { type: "interrupt" },
  ]);
  socket.receive({ type: "output.start", id: "b" }, new ArrayBuffer(480));
  expect(call.state.speaking).toBe(true);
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

it.each([
  { rate: 16_000, second: 32_000 },
  { rate: 24_000, second: 48_000 },
])("skips only new audio more than a second behind", async (input) => {
  vi.stubGlobal("QwenPaw", fakeHost({}, input.rate));
  const { call, socket } = await connected();
  browser.speak(480, 0.25); // half a frame
  socket.bufferedAmount = input.second + 1;
  browser.speak(960, 0.5);
  expect(audio(socket)).toEqual([]);
  expect(call.state.phase).toBe("live");
  socket.bufferedAmount = input.second;
  browser.speak(960, 0.75);
  // Nothing from before the gap is joined to what follows it.
  const frames = audio(socket);
  expect(frames).toHaveLength(1);
  const [frame] = frames;
  expect(frame).toHaveLength(input.rate / 50); // 20 ms
  expect(Math.abs(frame[0] - 0.5 * 32767)).toBeLessThan(2);
  expect(Math.abs(frame.at(-1)! - 0.75 * 32767)).toBeLessThan(2);
  // The filter rings a little around the step, far from the 0.25 before it.
  expect(Math.min(...frame)).toBeGreaterThan(0.45 * 32767);
});

it("sends every control message while the upload is behind", async () => {
  const { call, socket } = await connected();
  socket.receive(
    { type: "ready" },
    { type: "output.start", id: "a" },
  );
  socket.bufferedAmount = 64_000;
  call.stopSpeaking();
  call.toggleMute();
  call.setApprovalLevel("AUTO");
  call.hangup();
  expect(socket.json().slice(-5)).toEqual([
    { type: "output.done", id: "a", played: "none" },
    { type: "interrupt" },
    { type: "input.discard" },
    { type: "session.settings", approval_level: "AUTO" },
    { type: "stop" },
  ]);
});

it.each(["closed", "microphone"])(
  "reports a failure (%s) once, also while the upload is behind",
  async (failure) => {
    const { call, socket } = await connected();
    socket.bufferedAmount = 64_000;
    browser.speak();
    if (failure === "microphone") browser.track.onended?.();
    socket.close();
    browser.track.onended?.();
    expect(call.state).toMatchObject({ phase: "failed", failure });
    expect(browser.track.stop).toHaveBeenCalledOnce();
  },
);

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

it.each(["addModule", "resume"] as const)(
  "releases the microphone at once when the call ends during %s",
  async (step) => {
    const pending = vi.fn(() => new Promise<void>(() => {}));
    browser.steps[step] = pending;
    const { call } = dial();
    await vi.waitFor(() => expect(pending).toHaveBeenCalled());
    call.hangup();
    expect(browser.track.stop).toHaveBeenCalledOnce();
    browser.contexts.forEach((ctx) => expect(ctx.close).toHaveBeenCalled());
  },
);

it("opens no audio for a microphone that is allowed after hanging up", async () => {
  const { call } = dial();
  call.hangup(); // the browser has not answered yet
  await vi.waitFor(() => expect(browser.track.stop).toHaveBeenCalledOnce());
  expect(browser.contexts).toHaveLength(1); // only what plays, and closed
  expect(browser.contexts[0].close).toHaveBeenCalled();
});

it("leaves a call that is not ready yet at once", async () => {
  const { call, onHistoryChanged } = dial();
  await vi.waitFor(() => expect(browser.sockets).toHaveLength(1));
  const [socket] = browser.sockets;
  socket.open();
  call.hangup();
  expect(socket.json().slice(-1)).toEqual([{ type: "stop" }]);
  expect(socket.readyState).toBe(3);
  expect(call.state.phase).toBe("ended");
  expect(onHistoryChanged).toHaveBeenCalledExactlyOnceWith("chat");
});

it("gives up on a host that never gets ready", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  const { call } = dial();
  await vi.waitFor(() => expect(browser.sockets).toHaveLength(1));
  vi.advanceTimersByTime(20_000);
  expect(call.state.failure).toBe("session");
});

it.each(["addModule", "resume"] as const)(
  "fails if the microphone ends while %s is pending",
  async (step) => {
    const pending = vi.fn(() => new Promise<void>(() => {}));
    browser.steps[step] = pending;
    const { call } = dial();
    await vi.waitFor(() => expect(pending).toHaveBeenCalled());
    browser.track.onended?.();
    await vi.waitFor(() => expect(call.state.failure).toBe("microphone"));
    expect(browser.track.stop).toHaveBeenCalledOnce();
    expect(fetch).not.toHaveBeenCalled();
    expect(browser.sockets).toHaveLength(0);
  },
);

it("checks the track before handing off, even before ended is dispatched", async () => {
  browser.steps.resume = async () => {
    Object.assign(browser.track, { readyState: "ended" });
  };
  const { call } = dial();
  await vi.waitFor(() => expect(call.state.failure).toBe("microphone"));
  expect(browser.track.stop).toHaveBeenCalledOnce();
  expect(fetch).not.toHaveBeenCalled();
});
