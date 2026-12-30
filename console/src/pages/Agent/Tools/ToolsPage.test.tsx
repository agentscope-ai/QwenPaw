import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
const state = vi.hoisted(() => ({
  plugin: false,
  search: false,
  loadTools: vi.fn(),
  saveToolConfig: vi.fn(),
  toggleEnabled: vi.fn(),
  enableAll: vi.fn(),
  disableAll: vi.fn(),
}));
vi.mock("react-i18next", async (importOriginal) => {
  const actual = await importOriginal<typeof import("react-i18next")>();
  const { createInstance } = await import("i18next");
  const en = await import("../../../locales/en.json");
  const zh = await import("../../../locales/zh.json");
  const i18n = createInstance();
  await i18n.init({
    lng: "en",
    fallbackLng: "en",
    resources: {
      en: { translation: en.default },
      zh: { translation: zh.default },
    },
  });
  return { ...actual, useTranslation: () => ({ t: i18n.t.bind(i18n), i18n }) };
});
vi.mock("./useTools", () => ({
  useTools: () => ({
    tools: state.search
      ? [
          {
            name: "web_search",
            enabled: true,
            description: "Search",
            config_fields: [
              { name: "provider", type: "select", label: "Provider" },
            ],
          },
        ]
      : state.plugin
      ? [
          {
            name: "read_file",
            description: "Plugin original text",
            enabled: true,
            source_plugin_id: "example",
          },
        ]
      : [
          {
            name: "read_file",
            description: "Read file contents",
            enabled: true,
          },
          { name: "append_file", description: "Append text", enabled: false },
        ],
    loading: false,
    error: null,
    ready: true,
    batchLoading: false,
    ...state,
    toggleAsyncExecution: vi.fn(),
  }),
}));
vi.mock("./WebSearchConfigModal", () => ({
  SearchSummary: () => null,
  WebSearchConfigModal: ({
    onSave,
  }: {
    onSave: (values: Record<string, unknown>) => Promise<void>;
  }) => (
    <button
      onClick={() =>
        void onSave({
          provider: "example",
          provider_plugin_id: "example-search",
        }).catch(() => undefined)
      }
    >
      Save search
    </button>
  ),
}));
import ToolsPage from "./index";
import { useTranslation } from "react-i18next";
beforeEach(async () => {
  vi.clearAllMocks();
  state.plugin = false;
  state.search = false;
  await useTranslation().i18n.changeLanguage("en");
});
describe("ToolsPage", () => {
  it("refreshes the card after losing a plugin save response", async () => {
    state.search = true;
    state.saveToolConfig.mockRejectedValueOnce(new TypeError("offline"));
    const { container } = render(<ToolsPage />);
    fireEvent.click(
      container.querySelector('[data-settings-open="web-search"]')!,
    );
    fireEvent.click(await screen.findByText("Save search"));
    await waitFor(() =>
      expect(state.loadTools).toHaveBeenCalledWith({ background: true }),
    );
    expect(state.saveToolConfig).toHaveBeenCalledTimes(1);
  });
  it("keeps plugin names and descriptions untranslated in Chinese", async () => {
    state.plugin = true;
    await useTranslation().i18n.changeLanguage("zh");
    render(<ToolsPage />);
    expect(
      screen.getByRole("heading", { name: "read_file" }),
    ).toBeInTheDocument();
    expect(screen.getByText("Plugin original text")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "未分类" })).toBeInTheDocument();
    expect(screen.queryByText("读取文件")).not.toBeInTheDocument();
  });
  it("shows translated names and purposes and searches Chinese text", async () => {
    await useTranslation().i18n.changeLanguage("zh");
    render(<ToolsPage />);
    expect(
      screen.getByRole("heading", { name: "读取文件" }),
    ).toBeInTheDocument();
    await waitFor(() =>
      expect(
        screen.getByText("读取文本文件，查看内容或指定行。"),
      ).toBeVisible(),
    );
    fireEvent.change(screen.getByRole("textbox"), {
      target: { value: "追加" },
    });
    expect(
      screen.getByRole("heading", { name: "追加内容" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("heading", { name: "读取文件" }),
    ).not.toBeInTheDocument();
  });
  it("hides empty groups and filters with trimmed case-insensitive input", () => {
    render(<ToolsPage />);
    fireEvent.change(screen.getByRole("textbox"), {
      target: { value: "missing tool" },
    });
    expect(screen.getByRole("status")).toHaveTextContent("No matching tools");
    expect(screen.queryByRole("region")).not.toBeInTheDocument();
    fireEvent.change(screen.getByRole("textbox"), {
      target: { value: "  APPEND  " },
    });
    expect(
      screen.getByRole("region", { name: "Files & code" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("heading", { name: "Read files" }),
    ).not.toBeInTheDocument();
  });
  it("exposes an accessible switch for a disabled tool", () => {
    render(<ToolsPage />);
    fireEvent.click(
      screen.getByRole("switch", { name: "Enable Append to files" }),
    );
    expect(state.toggleEnabled).toHaveBeenCalledWith(
      expect.objectContaining({ name: "append_file", enabled: false }),
    );
  });
});
