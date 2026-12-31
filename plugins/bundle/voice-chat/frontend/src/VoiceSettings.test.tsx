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

it("prefills the only choice on first use but never replaces a lost choice", async () => {
  const fetch = vi.fn(async () => Response.json({ models: [models[0]] }));
  vi.stubGlobal("QwenPaw", { host: { useLocale: () => "en", fetch, Link } });
  const view = render(<VoiceSettings />, { wrapper: App });
  expect(await screen.findByRole("button", { name: "Save" })).toBeEnabled();
  expect(screen.getByText(/DashScope · Qwen Audio/)).toBeInTheDocument();
  expect(fetch).toHaveBeenCalledOnce();
  view.unmount();

  fetch.mockResolvedValueOnce(
    Response.json({ ...models[1], models: [models[0]] }),
  );
  render(<VoiceSettings />, { wrapper: App });
  expect(
    await screen.findByText(/previous model is unavailable/),
  ).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
});

it.each([true, false])(
  "requires an explicit alias selection (standard models available: %s)",
  async (hasStandard) => {
    const alias = {
      provider_id: "proxy",
      provider_name: "Gateway",
      model: "voice-prod",
      name: "Production",
    };
    const choices = {
      models: hasStandard ? [models[0]] : [],
      gateway_aliases: [alias],
    };
    const fetch = vi.fn(async (path: string) => {
      if (path === "/realtime-voice/capabilities")
        return Response.json(choices);
      return Response.json({ ok: true });
    });
    vi.stubGlobal("QwenPaw", { host: { useLocale: () => "en", fetch, Link } });
    const view = render(<VoiceSettings />, { wrapper: App });
    const toggle = await screen.findByRole("checkbox", {
      name: /GPT-Live alias/,
    });
    expect(toggle).not.toBeChecked();
    if (hasStandard) {
      expect(screen.getByText(/DashScope · Qwen Audio/)).toBeInTheDocument();
    } else {
      expect(screen.getByText(/check the box above/)).toBeInTheDocument();
      expect(screen.queryByRole("combobox")).toBeNull();
    }
    fireEvent.click(toggle);
    const save = screen.getByRole("button", { name: "Save" });
    expect(save).toBeDisabled();
    expect(screen.getByText(/Chat-only models/)).toBeInTheDocument();
    expect(fetch).toHaveBeenCalledOnce();
    fireEvent.mouseDown(screen.getByRole("combobox"));
    fireEvent.click(
      await screen.findByText(/Gateway · Production \(voice-prod\)/),
    );
    fireEvent.click(save);
    await screen.findByText(/Saved for your next call/);
    expect(fetch).toHaveBeenLastCalledWith(
      "/plugins/voice-chat/config",
      expect.objectContaining({
        method: "PATCH",
        body: JSON.stringify({
          config: { provider_id: "proxy", model: "voice-prod" },
        }),
      }),
    );
    view.unmount();

    fetch.mockResolvedValueOnce(
      Response.json({ ...choices, ...alias, models: [] }),
    );
    render(<VoiceSettings />, { wrapper: App });
    expect(await screen.findByRole("checkbox")).toBeChecked();
    expect(screen.getByText(/Gateway · Production/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  },
);

it.each([
  ["en", "No voice models available", "DashScope (Beijing)"],
  ["zh-CN", "暂无可选语音模型", "百炼（北京）"],
])(
  "shows setup examples, not selectable models, in %s",
  async (locale, title, dashscope) => {
    vi.stubGlobal("QwenPaw", {
      host: {
        useLocale: () => locale,
        Link,
        fetch: async () =>
          Response.json({
            models: [],
            suggested_models: {
              dashscope: models[0].model,
              openai: models[1].model,
              "openai-response": models[1].model,
            },
          }),
      },
    });
    render(<VoiceSettings />, { wrapper: App });
    expect(await screen.findByText(title)).toBeInTheDocument();
    expect(screen.getByText(dashscope)).toHaveTextContent(models[0].model);
    expect(screen.getByText("OpenAI")).toHaveTextContent(models[1].model);
    expect(screen.getAllByRole("listitem")).toHaveLength(2);
    expect(screen.getByText(/Live WebSocket/)).toBeInTheDocument();
    expect(screen.getByRole("link")).toHaveAttribute("href", "host:/models");
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(screen.queryByRole("combobox")).toBeNull();
  },
);
