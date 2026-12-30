import React from "react";
import { App } from "antd";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { voiceApi, type VoiceModel } from "./api";
import { VoiceEntry, VoicePanel } from "./VoicePanel";
import VoiceSettings from "./VoiceSettings";
import { fakeBrowser, fakeHost, session } from "./testFakes";

afterEach(() => vi.unstubAllGlobals());

const panel = (
  chatId?: string,
  agentId = "agent",
  createChat = async () => "new",
) => (
  <App>
    <VoiceEntry />
    <VoicePanel
      agentId={agentId}
      chatId={chatId}
      createChat={createChat}
      refreshHistory={() => {}}
    />
  </App>
);

// Typed text always takes the chat's own send and steer path, even if the
// voice model could take text.
it.each([
  { name: "text: true", ready: { text: true } },
  { name: "text: false", ready: { text: false } },
])("talks and leaves the composer alone: $name", async ({ ready }) => {
  const { sockets, speak } = fakeBrowser();
  vi.stubGlobal("QwenPaw", fakeHost());
  render(panel("chat"));
  fireEvent.click(
    await screen.findByRole("button", { name: "Start voice chat" }),
  );
  await vi.waitFor(() => expect(sockets).toHaveLength(1));
  const [socket] = sockets;
  act(() => {
    socket.open();
    socket.receive({ type: "ready", ...ready });
  });
  expect(screen.getByText("Listening")).toBeInTheDocument();
  speak(9600);
  expect(socket.sent.some((data) => typeof data !== "string")).toBe(true);

  act(() => socket.receive({ type: "input.final", text: "check the disk" }));
  expect(screen.getByText("check the disk")).toBeInTheDocument();
  fireEvent.click(screen.getAllByRole("button", { name: "Hang up" })[0]);
  expect(socket.json().at(-1)).toEqual({ type: "stop" });

  expect(socket.json().map(({ type }) => type)).not.toContain("input.text");
});

// The call belongs to the visit of the chat in which it was started. Coming
// back to that chat is another visit.
it.each([
  { name: "the same chat", chats: ["a"], connects: "a" },
  { name: "a new chat, which it creates", chats: [undefined], connects: "new" },
  { name: "another chat", chats: ["a", "b"] },
  { name: "the same chat, opened again", chats: ["a", "b", "a"] },
  { name: "a chat opened from a new one", chats: [undefined, "b"] },
  { name: "a new chat, opened again", chats: [undefined, "b", undefined] },
  {
    name: "the same chat, after another agent",
    chats: ["a", "a", "a"],
    agents: ["agent", "other", "agent"],
  },
])(
  "answers the microphone prompt in $name",
  async ({ chats, agents, connects }) => {
    const { sockets, track, getUserMedia } = fakeBrowser();
    let grant = () => {};
    getUserMedia.mockReturnValue(
      new Promise((resolve) => {
        grant = () => resolve({ getAudioTracks: () => [track] });
      }),
    );
    const { host, fetch } = fakeHost();
    vi.stubGlobal("QwenPaw", { host, fetch });
    const createChat = vi.fn(async () => "new");
    const visit = (chatId?: string, agentId?: string) =>
      panel(chatId, agentId, createChat);
    const { rerender } = render(visit(chats[0]));
    fireEvent.click(
      await screen.findByRole("button", { name: "Start voice chat" }),
    );
    chats.slice(1).forEach((chat, i) => rerender(visit(chat, agents?.[i + 1])));
    grant();
    const sessions = () =>
      fetch.mock.calls.filter(([path]) => path.endsWith("/sessions"));
    if (connects) {
      if (!chats[0]) {
        await vi.waitFor(() => expect(createChat).toHaveBeenCalledOnce());
        rerender(visit(connects)); // the page opens the chat of the call
      }
      await vi.waitFor(() => expect(sockets).toHaveLength(1));
      const body = JSON.parse(sessions()[0][1]!.body as string);
      expect(body.chat_id).toBe(connects);
      expect(createChat).toHaveBeenCalledTimes(chats[0] ? 0 : 1);
      expect(track.stop).not.toHaveBeenCalled();
      return;
    }
    await vi.waitFor(() => expect(track.stop).toHaveBeenCalledOnce());
    await act(async () => {});
    expect(createChat).not.toHaveBeenCalled();
    expect(sessions()).toEqual([]);
    expect(sockets).toEqual([]);
    expect(screen.queryByRole("button", { name: "Hang up" })).toBeNull();
  },
);

// Leaving the chat cannot wait for a step of the microphone setup.
it.each(["addModule", "resume"] as const)(
  "releases the microphone on leaving the chat during %s",
  async (step) => {
    const { steps, track } = fakeBrowser();
    const pending = vi.fn(() => new Promise<void>(() => {}));
    steps[step] = pending;
    vi.stubGlobal("QwenPaw", fakeHost());
    const { rerender } = render(panel("a"));
    fireEvent.click(
      await screen.findByRole("button", { name: "Start voice chat" }),
    );
    await vi.waitFor(() => expect(pending).toHaveBeenCalled());
    expect(track.stop).not.toHaveBeenCalled();
    rerender(panel("b"));
    expect(track.stop).toHaveBeenCalledOnce();
    expect(screen.queryByRole("button", { name: "Hang up" })).toBeNull();
  },
);

const [bailian, openai] = [
  {
    provider_id: "dashscope",
    provider_name: "DashScope",
    model: "qwen-audio-4.0-realtime-preview",
    name: "Qwen Audio",
  },
  {
    provider_id: "openai",
    provider_name: "OpenAI",
    model: "gpt-live-1.2",
    name: "GPT-Live",
  },
];

/** A host that, like the real one, refuses any model but the selected one. */
function selectionHost(selected?: VoiceModel) {
  const state = { selected, calls: [] as string[] };
  const fetch = vi.fn(async (path: string, init?: RequestInit) => {
    if (path.endsWith("/capabilities"))
      return Response.json({
        ...state.selected,
        enabled: true,
        configured: !!state.selected,
        models: [bailian, openai],
      });
    const body = JSON.parse(init!.body as string);
    if (path.endsWith("/config")) {
      state.selected = [bailian, openai].find(
        ({ model }) => model === body.config.model,
      );
      return Response.json({ ok: true });
    }
    state.calls.push(body.provider_id);
    return body.model === state.selected?.model
      ? Response.json({ ...session, input_rate: 24_000 })
      : new Response(null, { status: 409 });
  });
  const { host } = fakeHost({ fetch, Link: () => null });
  vi.stubGlobal("QwenPaw", { host });
  return { state, fetch };
}

const button = (name: string) => screen.findByRole("button", { name });

/** Where this button says that the audio goes. */
async function expectHint(name: string, text: RegExp) {
  const target = await button(name);
  fireEvent.mouseEnter(target);
  expect(await screen.findByText(text)).toBeInTheDocument();
  fireEvent.mouseLeave(target);
}

it.each([
  { name: "another provider", before: bailian, hint: /go to DashScope/ },
  { name: "the first model", hint: /Choose a configured/ },
])(
  "calls $name that was saved beside the open chat",
  async ({ before, hint }) => {
    const { sockets } = fakeBrowser();
    const { state } = selectionHost(before);
    render(
      <>
        {panel("chat")}
        <App>
          <VoiceSettings />
        </App>
      </>,
    );
    await expectHint("Start voice chat", hint);
    fireEvent.mouseDown(await screen.findByRole("combobox"));
    fireEvent.click(await screen.findByText(/OpenAI · GPT-Live/));
    fireEvent.click(await button("Save"));
    await expectHint("Start voice chat", /go to OpenAI/);
    expect(state.calls).toEqual([]);
    fireEvent.click(await button("Start voice chat"));
    await vi.waitFor(() => expect(sockets).toHaveLength(1));
    expect(state.calls).toEqual(["openai"]);
  },
);

// The user agreed to send audio to the provider that the button named.
it.each(["before the call", "during the microphone prompt"])(
  "asks again when another tab changed the provider %s",
  async (when) => {
    const { sockets, track, getUserMedia } = fakeBrowser();
    const { state } = selectionHost(bailian);
    let grant = () => {};
    getUserMedia.mockReturnValueOnce(
      new Promise((resolve) => {
        grant = () => resolve({ getAudioTracks: () => [track] });
      }),
    );
    render(panel("chat"));
    const start = await button("Start voice chat");
    if (when === "before the call") state.selected = openai;
    fireEvent.click(start);
    expect(getUserMedia).toHaveBeenCalledOnce(); // within the click
    state.selected = openai;
    grant();
    expect(await screen.findByText(/Could not connect/)).toBeInTheDocument();
    await expectHint("Call again", /go to OpenAI/);
    expect(state.calls).toEqual(["dashscope"]);
    expect(getUserMedia).toHaveBeenCalledOnce();
    expect(track.stop).toHaveBeenCalledOnce();
    fireEvent.click(await button("Call again"));
    expect(getUserMedia).toHaveBeenCalledTimes(2);
    await vi.waitFor(() => expect(sockets).toHaveLength(1));
    expect(state.calls).toEqual(["dashscope", "openai"]);
  },
);

it("finds a first model that another tab has configured", async () => {
  const { sockets, getUserMedia } = fakeBrowser();
  const { state } = selectionHost();
  render(panel("chat"));
  await expectHint("Start voice chat", /Choose a configured/);
  state.selected = openai;
  fireEvent.click(await button("Start voice chat"));
  await expectHint("Start voice chat", /go to OpenAI/);
  expect(getUserMedia).not.toHaveBeenCalled();
  fireEvent.click(await button("Start voice chat"));
  await vi.waitFor(() => expect(sockets).toHaveLength(1));
  expect(state.calls).toEqual(["openai"]);
});

it("keeps a live call when the model changes", async () => {
  const { sockets, track } = fakeBrowser();
  const { state } = selectionHost(bailian);
  render(panel("chat"));
  fireEvent.click(await button("Start voice chat"));
  await vi.waitFor(() => expect(sockets).toHaveLength(1));
  act(() => {
    sockets[0].open();
    sockets[0].receive({ type: "ready" });
  });
  await act(() => voiceApi.saveModel(openai));
  expect(screen.getByText("Listening")).toBeInTheDocument();
  expect(track.stop).not.toHaveBeenCalled();
  expect(sockets[0].json().map(({ type }) => type)).toEqual(["auth"]);
  fireEvent.click(screen.getAllByRole("button", { name: "Hang up" })[0]);
  await expectHint("Start voice chat", /go to OpenAI/);
  expect(state.calls).toEqual(["dashscope"]);
});

it("ignores an older selection that arrives late, and stops on leaving", async () => {
  fakeBrowser();
  const { fetch } = selectionHost(bailian);
  let answer = () => {};
  const old = Response.json({ ...bailian, enabled: true, configured: true });
  fetch.mockReturnValueOnce(
    new Promise((resolve) => {
      answer = () => resolve(old);
    }),
  );
  const view = render(panel("chat"));
  await act(() => voiceApi.saveModel(openai));
  await act(async () => answer());
  await expectHint("Start voice chat", /go to OpenAI/);
  view.unmount();
  const requests = fetch.mock.calls.length;
  await voiceApi.saveModel(bailian);
  expect(fetch).toHaveBeenCalledTimes(requests + 1);
});
