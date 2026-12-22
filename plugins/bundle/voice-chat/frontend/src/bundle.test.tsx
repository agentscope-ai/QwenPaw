import { readFileSync } from "node:fs";
import React from "react";
import ReactDOM from "react-dom";
import * as antd from "antd";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { ChatPanelProps, ChatResponseSlotFn } from "@qwenpaw/plugin-sdk";
import { fakeBrowser, fakeHost } from "./testFakes";

afterEach(() => vi.unstubAllGlobals());

it("runs one call per chat from the packaged bundle", async () => {
  const { sockets, track } = fakeBrowser();
  const { host } = fakeHost({ React, ReactDOM, antd });
  const panel = vi.fn();
  const addPrefix = vi.fn();
  const prepend = vi.fn();
  const add = vi.fn();
  vi.stubGlobal("QwenPaw", {
    host,
    chat: { panel, sender: { addPrefix }, response: { prepend } },
    route: { add },
    menu: { add },
  });
  // Like the Console blob loader, evaluate one file without a module base.
  const source = readFileSync("../dist/index.js", "base64");
  await import(/* @vite-ignore */ "data:text/javascript;base64," + source);
  const Panel = panel.mock.calls[0][1] as React.ComponentType<ChatPanelProps>;

  const createChat = vi.fn(async () => "new");
  const refreshHistory = vi.fn();
  const page = (chatId?: string, agentId = "agent") => (
    <antd.App>
      {addPrefix.mock.calls[0][1]}
      <Panel {...{ agentId, chatId, createChat, refreshHistory }} />
    </antd.App>
  );
  const view = render(page());
  const click = (name: string) =>
    fireEvent.click(screen.getByRole("button", { name }));
  await screen.findByRole("button", { name: "Start voice chat" });
  click("Start voice chat");
  await vi.waitFor(() => expect(sockets).toHaveLength(1));
  expect(createChat).toHaveBeenCalledExactlyOnceWith("Voice chat");
  view.rerender(page("new"));
  act(() => {
    sockets[0].open();
    sockets[0].receive(
      { type: "ready" },
      { type: "proposal", command_id: "1", text: "Delete it" },
      { type: "history.changed" },
    );
  });
  expect(screen.getByText("Delete it")).toBeInTheDocument();
  expect(refreshHistory).toHaveBeenCalledOnce();
  click("Confirm");
  expect(sockets[0].json().at(-1)).toEqual({
    type: "confirm",
    command_id: "1",
  });

  // Another chat hangs up and never receives this call's history.
  view.rerender(page("other"));
  expect(sockets[0].json().at(-1)).toEqual({ type: "stop" });
  act(() => sockets[0].close());
  expect(refreshHistory).toHaveBeenCalledOnce();
  expect(screen.queryByRole("region", { name: "Voice chat" })).toBeNull();
  click("Start voice chat");
  await vi.waitFor(() => expect(sockets).toHaveLength(2));
  act(() => sockets[1].close());
  expect(screen.getByText(/Could not connect/)).toBeInTheDocument();
  click("Call again");
  await vi.waitFor(() => expect(sockets).toHaveLength(3));
  sockets[2].open();
  view.unmount();
  expect(sockets[2].json().at(-1)).toEqual({ type: "stop" });
  expect(track.stop).toHaveBeenCalledTimes(3);

  const label = prepend.mock.calls[0][1] as ChatResponseSlotFn;
  const reply = (metadata: object) => ({ data: { output: [{ metadata }] } });
  expect(label(reply({}))).toBeNull();
  render(<>{label(reply({ qwenpaw_voice: { interrupted: true } }))}</>);
  expect(screen.getByText("Voice chat · interrupted")).toBeInTheDocument();
});
