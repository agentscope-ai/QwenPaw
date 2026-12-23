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
