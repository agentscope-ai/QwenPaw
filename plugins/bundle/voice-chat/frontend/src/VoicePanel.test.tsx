import React from "react";
import { App } from "antd";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { VoiceEntry, VoicePanel } from "./VoicePanel";
import { fakeBrowser, fakeHost } from "./testFakes";

afterEach(() => vi.unstubAllGlobals());

// Typed text always takes the chat's own send and steer path, even if the
// voice model could take text.
it.each([
  { name: "text: true", ready: { text: true } },
  { name: "text: false", ready: { text: false } },
])("talks and leaves the composer alone: $name", async ({ ready }) => {
  const { sockets, speak } = fakeBrowser();
  vi.stubGlobal("QwenPaw", fakeHost());
  render(
    <App>
      <VoiceEntry />
      <VoicePanel
        agentId="agent"
        chatId="chat"
        createChat={async () => "new"}
        refreshHistory={() => {}}
      />
    </App>,
  );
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
    const panel = (chatId?: string, agentId = "agent") => (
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
    const { rerender } = render(panel(chats[0]));
    fireEvent.click(
      await screen.findByRole("button", { name: "Start voice chat" }),
    );
    chats.slice(1).forEach((chat, i) => rerender(panel(chat, agents?.[i + 1])));
    grant();
    const sessions = () =>
      fetch.mock.calls.filter(([path]) => path.endsWith("/sessions"));
    if (connects) {
      if (!chats[0]) {
        await vi.waitFor(() => expect(createChat).toHaveBeenCalledOnce());
        rerender(panel(connects)); // the page opens the chat of the call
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
