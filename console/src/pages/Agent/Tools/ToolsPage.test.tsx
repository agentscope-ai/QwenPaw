import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
vi.mock("@agentscope-ai/design", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  Popover: (await import("antd")).Popover,
  Button: (await import("antd")).Button,
}));
const state = vi.hoisted(() => ({
  plugin: false,
  needsRefresh: false,
  individual: false,
  toggleEnabled: vi.fn(),
  applyBatch: vi.fn(),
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
    tools: state.plugin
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
    retryNames: [],
    unverified: state.needsRefresh ? ["read_file", "append_file"] : [],
    recovery:
      state.needsRefresh && !state.individual
        ? {
            names: ["read_file", "append_file"],
            failed: ["read_file", "append_file"],
            denied: [],
          }
        : undefined,
    ...state,
    toggleAsyncExecution: vi.fn(),
    loadTools: vi.fn(),
    saveToolConfig: vi.fn(),
  }),
}));
import ToolsPage from "./index";
import { useTranslation } from "react-i18next";
beforeEach(async () => {
  vi.clearAllMocks();
  state.plugin = false;
  state.needsRefresh = false;
  state.individual = false;
  await useTranslation().i18n.changeLanguage("en");
});
describe("ToolsPage", () => {
  it("keeps unresolved switches in All only until a verified read", () => {
    state.needsRefresh = true;
    const { rerender } = render(<ToolsPage />);
    expect(screen.getByText("All")).toHaveTextContent("2");
    expect(screen.queryByRole("switch")).toBeNull();
    expect(screen.getAllByRole("status", { name: /Unconfirmed/ })).toHaveLength(
      2,
    );
    for (const label of ["Enabled", "Disabled"]) {
      const filter = screen.getByText(label);
      expect(filter).toHaveTextContent("0");
      fireEvent.click(filter);
      expect(screen.queryByRole("switch")).toBeNull();
      expect(screen.queryByRole("status", { name: /Unconfirmed/ })).toBeNull();
    }
    state.needsRefresh = false;
    rerender(<ToolsPage />);
    expect(screen.getByText("Disabled")).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(screen.getByText("Enabled")).toHaveTextContent("1");
    expect(screen.getByText("Disabled")).toHaveTextContent("1");
    expect(screen.getAllByRole("switch")).toHaveLength(1);
    expect(state.applyBatch).not.toHaveBeenCalled();
  });

  it("offers a read, never a batch retry, for lost standalone receipts", () => {
    state.individual = true;
    state.needsRefresh = true;
    render(<ToolsPage />);
    const notice = screen.getByRole("alert");
    expect(notice).toHaveTextContent(/Unconfirmed/);
    expect(screen.queryByRole("switch")).toBeNull();
    expect(screen.getByRole("button", { name: "Refresh" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: /retry/i })).toBeNull();
  });
  it("persists only the layout and keeps global counts while filtering", () => {
    localStorage.removeItem("qwenpaw.tools.view");
    const { unmount } = render(<ToolsPage />);
    const view = () => screen.getByRole("button", { name: "List view" });
    expect(view()).toHaveAttribute("aria-pressed", "false");
    const search = screen.getByRole("textbox");
    fireEvent.change(search, { target: { value: " APPEND_file " } });
    fireEvent.click(view());
    expect(view()).toHaveAttribute("aria-pressed", "true");
    expect(search).toHaveValue(" APPEND_file ");
    expect(screen.getAllByRole("switch")).toHaveLength(1);
    fireEvent.click(screen.getByText("Enabled"));
    expect(screen.getByText("All")).toHaveTextContent("2");
    expect(screen.getByRole("status")).toHaveTextContent("No matching tools");
    fireEvent.click(screen.getByText("Clear filters"));
    expect(search).toHaveFocus();
    expect(screen.getAllByRole("switch")).toHaveLength(2);
    expect(state.applyBatch).not.toHaveBeenCalled();
    unmount();
    render(<ToolsPage />);
    expect(view()).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(screen.getByRole("button", { name: "Grid view" }));
    localStorage.removeItem("qwenpaw.tools.view");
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

it("moves focus, status and matching tools together with arrow keys", () => {
  render(<ToolsPage />);
  const all = screen.getByText("All");
  const enabled = screen.getByText("Enabled");
  const disabled = screen.getByText("Disabled");
  all.focus();
  for (const [key, target, tool] of [
    ["ArrowRight", enabled, "Disable Read files"],
    ["ArrowDown", disabled, "Enable Append to files"],
    ["ArrowUp", enabled, "Disable Read files"],
    ["ArrowLeft", all, null],
    ["ArrowLeft", disabled, "Enable Append to files"],
    ["ArrowRight", all, null],
  ] as const) {
    fireEvent.keyDown(document.activeElement!, { key });
    expect(target).toHaveFocus();
    expect(target).toHaveAttribute("aria-pressed", "true");
    expect(screen.getAllByRole("switch")).toHaveLength(tool ? 1 : 2);
    if (tool)
      expect(
        screen.getByRole("switch", { name: tool, checked: target === enabled }),
      ).toBeInTheDocument();
  }
});
