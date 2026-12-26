import { renderWithProviders } from "@/test/common_setup";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import TabbedEditor from "../../pages/Coding/TabbedEditor";
import FilesDrawer from "./FilesDrawer";
import FilesNavigator from "./FilesNavigator";
import { useNativeFileActions } from "./useNativeFileActions";
import type { FileTarget } from "./types";

const mocks = vi.hoisted(() => ({
  desktop: true,
  invoke: vi.fn(),
  previewKind: "binary",
}));
const message = vi.hoisted(() => ({ error: vi.fn(), warning: vi.fn() }));
const t = vi.hoisted(() => (key: string) => key);

vi.mock("@tauri-apps/api/core", () => ({
  invoke: mocks.invoke,
  isTauri: () => mocks.desktop,
}));
vi.mock("react-i18next", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react-i18next")>()),
  useTranslation: () => ({ t }),
}));
vi.mock("../../hooks/useAppMessage", () => ({
  useAppMessage: () => ({ message, modal: {} }),
}));
vi.mock("../../monacoSetup", () => ({}));
vi.mock("@monaco-editor/react", () => ({
  default: () => <div />,
  DiffEditor: () => <div />,
}));
vi.mock("../../hooks/useWorkspaceWatch", () => ({
  useWorkspaceWatch: vi.fn(),
}));
vi.mock("../../contexts/ThemeContext", () => ({
  useTheme: () => ({ isDark: false }),
}));
vi.mock("./useMemoryTagSupport", () => ({ useMemoryTagSupport: () => false }));
vi.mock("./FilesWorkspace", () => ({ default: () => <div /> }));
vi.mock("../../api/modules/projectDirectory", () => ({
  projectDirectoryApi: {
    get: vi.fn().mockResolvedValue({ path: "/p", workspace_dir: "/w" }),
  },
}));
vi.mock("../../api/modules/workspace", () => ({
  UploadConflictError: class extends Error {},
  workspaceApi: {
    getLocalFileUrl: (path: string, root = "project") => `${root}|${path}`,
    getFileDownloadUrl: (path: string) => path,
    getFileMetadata: vi.fn(async (path: string) => ({
      path,
      size: 2,
      modified_at: "",
      preview_kind: mocks.previewKind,
      etag: "",
    })),
    loadFile: vi.fn().mockResolvedValue({ content: "" }),
    loadFileText: vi.fn().mockResolvedValue({ content: "", etag: "" }),
    listDirectory: vi.fn(async () => ({
      directory: "",
      entries: [
        {
          name: "report.docx",
          path: "report.docx",
          kind: "file",
          size: 2,
          modified_at: "",
          preview_kind: "binary",
        },
      ],
      next_cursor: null,
      has_more: false,
    })),
    listFiles: vi.fn().mockResolvedValue([]),
    listMemoryFiles: vi.fn().mockResolvedValue([]),
    getSystemPromptFiles: vi.fn().mockResolvedValue([]),
  },
}));

const OPEN = "files.openWithDefaultApp";
const REVEAL = "files.revealInFileManager";

function renderDrawer(target: FileTarget) {
  return renderWithProviders(
    <FilesDrawer
      state={{ kind: "preview", target, trigger: null }}
      dispatch={vi.fn()}
      scope={{
        kind: "session",
        agentId: "default",
        sessionId: "s",
        chatId: "chat-1",
      }}
    />,
  );
}

function Navigator() {
  return (
    <FilesNavigator
      selectedPath=""
      onSelect={vi.fn()}
      activeMemoryGraphRoot={null}
      onShowMemoryGraph={vi.fn()}
      onShowFiles={vi.fn()}
      scope={{ kind: "agent", agentId: "default" }}
      nativeFileActions={useNativeFileActions()}
    />
  );
}

function Editor({ path }: { path: string }) {
  return (
    <TabbedEditor
      tabs={[
        {
          path,
          content: "",
          dirty: false,
          readOnly: true,
          previewKind: "binary",
        },
      ]}
      activeTabPath={path}
      scopeKey="agent:default"
      onTabSelect={vi.fn()}
      onTabClose={vi.fn()}
      onCloseOtherTabs={vi.fn()}
      onTabDirtyChange={vi.fn()}
      onTabContentChange={vi.fn()}
      nativeFileActions={useNativeFileActions()}
    />
  );
}

describe("native file actions", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.desktop = true;
    mocks.previewKind = "binary";
    mocks.invoke.mockResolvedValue(undefined);
    vi.spyOn(navigator, "userAgent", "get").mockReturnValue("X11; Linux");
    vi.spyOn(console, "warn").mockImplementation(() => {});
  });

  it("offers both actions where a file has no preview", async () => {
    renderDrawer({
      source: "workspace",
      path: "report.docx",
      root: "workspace",
    });
    const card = await screen.findByText("files.previewUnavailable");
    fireEvent.click(within(card).getByRole("button", { name: OPEN }));
    fireEvent.click(within(card).getByRole("button", { name: REVEAL }));
    expect(mocks.invoke.mock.calls).toEqual([
      [
        "open_workspace_item",
        {
          url: "workspace|report.docx",
          headers: expect.objectContaining({ "X-Chat-Id": "chat-1" }),
        },
      ],
      ["reveal_workspace_item", expect.anything()],
    ]);
  });

  it("offers both actions in the header of a previewable file", async () => {
    mocks.previewKind = "text";
    renderDrawer({ source: "workspace", path: "notes.txt" });
    fireEvent.click(await screen.findByRole("button", { name: REVEAL }));
    expect(mocks.invoke).toHaveBeenCalledWith(
      "reveal_workspace_item",
      expect.objectContaining({ url: "project|notes.txt" }),
    );
    expect(screen.getByRole("button", { name: OPEN })).toBeInTheDocument();
  });

  it("hides the actions in a browser", async () => {
    mocks.desktop = false;
    renderDrawer({ source: "workspace", path: "report.docx" });
    await screen.findByText("files.previewUnavailable");
    expect(screen.queryByRole("button", { name: OPEN })).toBeNull();
    expect(screen.queryByRole("button", { name: REVEAL })).toBeNull();
  });

  it("hides the actions for targets without a workspace path", async () => {
    renderDrawer({ source: "profile", path: "SOUL.md" });
    await screen.findByRole("button", { name: "common.copy" });
    expect(screen.queryByRole("button", { name: OPEN })).toBeNull();
  });

  it.each([
    ["launchable_file", OPEN, "warning", "files.openLaunchableBlocked"],
    ["status code 404", OPEN, "error", "files.openFailed"],
    ["no file manager", REVEAL, "error", "files.revealFailed"],
  ] as const)("reports %s", async (reason, button, level, expected) => {
    mocks.invoke.mockRejectedValue(reason);
    renderDrawer({ source: "workspace", path: "setup.exe" });
    const card = await screen.findByText("files.previewUnavailable");
    fireEvent.click(within(card).getByRole("button", { name: button }));
    await waitFor(() => expect(message[level]).toHaveBeenCalledWith(expected));
  });

  it("offers both actions in the file row context menu", async () => {
    renderWithProviders(<Navigator />);
    const row = await screen.findByRole("treeitem", { name: "report.docx" });
    fireEvent.contextMenu(row);
    fireEvent.click(await screen.findByRole("menuitem", { name: OPEN }));
    fireEvent.contextMenu(row);
    fireEvent.click(await screen.findByRole("menuitem", { name: REVEAL }));
    expect(mocks.invoke.mock.calls.map(([command]) => command)).toEqual([
      "open_workspace_item",
      "reveal_workspace_item",
    ]);
  });

  it("has no file row context menu in a browser", async () => {
    mocks.desktop = false;
    renderWithProviders(<Navigator />);
    fireEvent.contextMenu(
      await screen.findByRole("treeitem", { name: "report.docx" }),
    );
    expect(screen.queryByRole("menuitem")).toBeNull();
  });

  it("uses the root of the active editor tab", () => {
    renderWithProviders(<Editor path="workspace-root::docs/a.docx" />);
    fireEvent.click(screen.getByRole("button", { name: OPEN }));
    fireEvent.click(screen.getByRole("button", { name: REVEAL }));
    expect(mocks.invoke.mock.calls.map(([, args]) => args.url)).toEqual([
      "workspace|docs/a.docx",
      "workspace|docs/a.docx",
    ]);
  });
});
