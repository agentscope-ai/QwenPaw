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

// The call belongs to the chat that was open at the click.
it.each([
  { name: "another chat", from: "a", to: "b", connects: false },
  { name: "a chat opened from a new one", to: "b", connects: false },
  { name: "the chat it created", to: "new", connects: true },
])(
  "answers the microphone prompt after the chat became $name",
  async ({ from, to, connects }) => {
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
    const panel = (chatId?: string) => (
      <App>
        <VoiceEntry />
        <VoicePanel
          agentId="agent"
          chatId={chatId}
          createChat={createChat}
          refreshHistory={() => {}}
        />
      </App>
    );
    const { rerender } = render(panel(from));
    fireEvent.click(
      await screen.findByRole("button", { name: "Start voice chat" }),
    );
    const sessions = () =>
      fetch.mock.calls.filter(([path]) => path.endsWith("/sessions"));
    if (connects) {
      grant();
      await vi.waitFor(() => expect(createChat).toHaveBeenCalledOnce());
      rerender(panel(to));
      await vi.waitFor(() => expect(sockets).toHaveLength(1));
      expect(JSON.parse(sessions()[0][1]!.body as string).chat_id).toBe(to);
      expect(track.stop).not.toHaveBeenCalled();
      return;
    }
    rerender(panel(to));
    grant();
    await vi.waitFor(() => expect(track.stop).toHaveBeenCalledOnce());
    await act(async () => {});
    expect(createChat).not.toHaveBeenCalled();
    expect(sessions()).toEqual([]);
    expect(sockets).toEqual([]);
    expect(screen.queryByRole("button", { name: "Hang up" })).toBeNull();
  },
);
