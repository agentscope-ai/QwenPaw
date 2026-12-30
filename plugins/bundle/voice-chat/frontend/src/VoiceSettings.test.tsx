import React from "react";
import { App } from "antd";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import VoiceSettings from "./VoiceSettings";

afterEach(() => vi.unstubAllGlobals());

/** The host's component. It alone knows how to reach a page from here. */
const Link = ({ to, children }: { to: string; children: React.ReactNode }) => (
  <a href={"host:" + to}>{children}</a>
);

const models = [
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

it("selects an existing provider/model pair and keeps it on reload", async () => {
  let selected = models[0];
  let busy = true;
  const fetch = vi.fn(async (path: string, init: RequestInit) => {
    if (path === "/realtime-voice/capabilities")
      return Response.json({ ...selected, models });
    if (path !== "/plugins/voice-chat/config" || init.method !== "PATCH")
      throw new Error(path);
    if (busy) return new Response(null, { status: 409 });
    selected = models[1];
    return Response.json({ ok: true });
  });
  vi.stubGlobal("QwenPaw", { host: { useLocale: () => "en", fetch, Link } });
  const view = render(<VoiceSettings />, { wrapper: App });
  const save = await screen.findByRole("button", { name: "Save" });
  expect(save).toBeDisabled();
  expect(screen.getByText(/DashScope · Qwen Audio/)).toBeInTheDocument();
  fireEvent.mouseDown(screen.getByRole("combobox"));
  fireEvent.click(await screen.findByText(/OpenAI · GPT-Live/));
  fireEvent.click(save);
  expect(await screen.findByText(/End the call/)).toBeInTheDocument();
  expect(selected).toEqual(models[0]);
  busy = false;
  fireEvent.click(save);
  await waitFor(() => expect(selected).toEqual(models[1]));
  expect(fetch).toHaveBeenLastCalledWith(
    "/plugins/voice-chat/config",
    expect.objectContaining({
      method: "PATCH",
      body: JSON.stringify({
        config: { provider_id: "openai", model: "gpt-live-1.2" },
      }),
    }),
  );
  view.unmount();
  render(<VoiceSettings />, { wrapper: App });
  expect(await screen.findByText(/OpenAI · GPT-Live/)).toBeInTheDocument();
});

it("links to the provider catalog instead of allowing arbitrary model IDs", async () => {
  vi.stubGlobal("QwenPaw", {
    host: {
      useLocale: () => "en",
      Link,
      fetch: async () => Response.json({ models: [] }),
    },
  });
  render(<VoiceSettings />, { wrapper: App });
  expect(await screen.findByText(/No full-duplex/)).toBeInTheDocument();
  expect(screen.getByRole("link")).toHaveAttribute("href", "host:/models");
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.queryByRole("combobox")).toBeNull();
});
