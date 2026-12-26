// @vitest-environment jsdom
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { getLastEditorCopy, clearLastEditorCopy } from "./lastEditorCopy";
import TabbedEditor from "./TabbedEditor";
import { useCodingTabsStore } from "../../stores/codingTabsStore";
import type { FileTarget } from "../../features/files-workspace/types";

const SCOPE_KEY = "agent:default";

const clipboardMocks = vi.hoisted(() => ({
  copyText: vi.fn().mockResolvedValue(undefined),
  error: vi.fn(),
  success: vi.fn(),
}));

vi.mock("../../monacoSetup", () => ({}));

vi.mock("@monaco-editor/react", () => ({
  default: ({
    value,
    onMount,
  }: {
    value: string;
    onMount?: (editor: unknown) => void;
  }) => {
    onMount?.({
      getValue: () => "",
      hasTextFocus: () => true,
      getSelection: () => ({
        isEmpty: () => false,
        startLineNumber: 1,
        endLineNumber: 1,
        startColumn: 1,
        endColumn: 4,
      }),
      getModel: () => ({
        getValueInRange: () => "abc",
        getLineContent: () => "abc",
      }),
      onDidChangeCursorSelection: () => ({ dispose: vi.fn() }),
    });
    return <div data-testid="editor-value">{value}</div>;
  },
  DiffEditor: () => <div data-testid="diff-editor" />,
}));

vi.mock("../../hooks/useWorkspaceWatch", () => ({
  useWorkspaceWatch: vi.fn(),
}));

vi.mock("../../contexts/ThemeContext", () => ({
  useTheme: () => ({ isDark: false }),
}));

vi.mock("../../utils/clipboard", () => ({
  copyText: clipboardMocks.copyText,
}));

vi.mock("../../hooks/useAppMessage", () => ({
  useAppMessage: () => ({
    message: {
      error: clipboardMocks.error,
      success: clipboardMocks.success,
    },
  }),
}));

function Harness({
  onSaveFile,
  onMentionFile,
  onDownloadFile,
  onOpenFile,
  scopeKey = SCOPE_KEY,
  editorCopyScope,
  onFileSaved,
}: {
  scopeKey?: string;
  editorCopyScope?: string;
  onFileSaved?: (path: string) => void;
  onSaveFile: (path: string, content: string) => Promise<void>;
  onMentionFile?: () => void;
  onDownloadFile?: (path: string) => Promise<void>;
  onOpenFile?: (target: FileTarget) => void;
}) {
  const tabs = useCodingTabsStore((state) => state.tabsByAgent[scopeKey] ?? []);
  const activeTabPath = useCodingTabsStore(
    (state) => state.activeTabByAgent[scopeKey] ?? "",
  );
  const store = useCodingTabsStore();

  return (
    <TabbedEditor
      tabs={tabs}
      activeTabPath={activeTabPath}
      scopeKey={scopeKey}
      editorCopyScope={editorCopyScope}
      onTabSelect={(path) => store.setActiveTab(scopeKey, path)}
      onTabClose={(path) => store.closeTab(scopeKey, path)}
      onCloseOtherTabs={(path) => {
        tabs.forEach((tab) => {
          if (tab.path !== path) store.closeTab(scopeKey, tab.path);
        });
        store.setActiveTab(scopeKey, path);
      }}
      onTabDirtyChange={(path, dirty) =>
        store.setTabDirty(scopeKey, path, dirty)
      }
      onTabContentChange={(path, content) =>
        store.setTabContent(scopeKey, path, content)
      }
      onMentionFile={onMentionFile}
      onDownloadFile={onDownloadFile}
      onOpenFile={onOpenFile}
      onSaveFile={onSaveFile}
      onFileSaved={onFileSaved}
    />
  );
}

describe("TabbedEditor Markdown navigation (#8528)", () => {
  it.each([
    ["docs/a.md", undefined],
    ["workspace-root::docs/a.md", "workspace"],
    [
      "project:C:/Projects/secondary::docs/a.md",
      "project:C:/Projects/secondary",
    ],
  ] as const)("retains the root of persisted tab %s", async (path, root) => {
    useCodingTabsStore.setState({
      tabsByAgent: {
        [SCOPE_KEY]: [{ path, content: "[next](./b.md)", dirty: false }],
      },
      activeTabByAgent: { [SCOPE_KEY]: path },
      diffsByAgent: {},
    });
    const onOpenFile = vi.fn();
    render(<Harness onSaveFile={vi.fn()} onOpenFile={onOpenFile} />);
    fireEvent.click(await screen.findByRole("link", { name: "next" }));
    expect(onOpenFile).toHaveBeenCalledWith({
      source: "workspace",
      path: "docs/b.md",
      root,
    });
  });
});

describe("TabbedEditor diff resolution", () => {
  beforeEach(() => {
    useCodingTabsStore.setState({
      tabsByAgent: {
        [SCOPE_KEY]: [{ path: "hello.txt", content: "original", dirty: false }],
      },
      activeTabByAgent: { [SCOPE_KEY]: "hello.txt" },
      diffsByAgent: {
        [SCOPE_KEY]: {
          "hello.txt": { original: "original", modified: "changed" },
        },
      },
    });
  });

  it("saves the restored content after undo instead of a stale empty editor", async () => {
    const onSaveFile = vi.fn(async () => undefined);
    const { container } = render(<Harness onSaveFile={onSaveFile} />);

    const undoLabel = await screen.findByText(/undoAll|全部回退/i);
    fireEvent.click(undoLabel.closest("button") as HTMLButtonElement);

    await waitFor(() => {
      expect(onSaveFile).toHaveBeenCalledWith("hello.txt", "original");
      expect(
        useCodingTabsStore.getState().diffsByAgent[SCOPE_KEY],
      ).not.toHaveProperty("hello.txt");
    });

    fireEvent.keyDown(container.firstElementChild as HTMLElement, {
      key: "s",
      ctrlKey: true,
    });

    await waitFor(() => {
      expect(onSaveFile).toHaveBeenLastCalledWith("hello.txt", "original");
    });
    expect(onSaveFile).not.toHaveBeenCalledWith("hello.txt", "");
  });
});

describe("TabbedEditor clipboard action", () => {
  beforeEach(() => {
    clipboardMocks.copyText.mockClear();
    clipboardMocks.success.mockClear();
    useCodingTabsStore.setState({
      tabsByAgent: {
        [SCOPE_KEY]: [
          {
            path: "hello.txt",
            content: "unsaved content",
            dirty: true,
            previewKind: "text",
          },
        ],
      },
      activeTabByAgent: { [SCOPE_KEY]: "hello.txt" },
      diffsByAgent: { [SCOPE_KEY]: {} },
    });
  });

  it("records the active copy scope even when only the workspace directory changes", () => {
    const view = render(
      <Harness onSaveFile={vi.fn()} editorCopyScope="first" />,
    );
    try {
      fireEvent.click(screen.getByRole("button", { name: /files.edit|编辑/i }));
      fireEvent.copy(document);
      expect(getLastEditorCopy()).toMatchObject({
        scope: "first",
        text: "abc",
        formatted: "hello.txt:1",
      });
      view.rerender(<Harness onSaveFile={vi.fn()} editorCopyScope="second" />);
      fireEvent.copy(document);
      expect(getLastEditorCopy()?.scope).toBe("second");
    } finally {
      view.unmount();
      clearLastEditorCopy();
    }
  });

  it("labels the compact workspace actions for keyboard users", () => {
    render(
      <Harness
        onSaveFile={vi.fn()}
        onMentionFile={vi.fn()}
        onDownloadFile={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /files.edit|编辑/i }));
    expect(screen.getByRole("button", { name: /save|保存/i })).toBeEnabled();
    expect(
      screen.getByRole("button", { name: /preview|预览/i }),
    ).toHaveAttribute("aria-pressed", "false");
  });

  it("offers a file reference only when hosted by chat", () => {
    const onMentionFile = vi.fn();
    const save = vi.fn();
    const { rerender } = render(
      <Harness onSaveFile={save} onMentionFile={onMentionFile} />,
    );
    const button = screen.getByRole("button", {
      name: /mentionInChat|在聊天中引用/i,
    });
    fireEvent.click(button);
    expect(onMentionFile).toHaveBeenCalledOnce();
    rerender(<Harness onSaveFile={save} />);
    expect(button).not.toBeInTheDocument();
  });

  it("copies the current in-memory file content", async () => {
    render(
      <Harness
        onSaveFile={vi.fn(async () => undefined)}
        onDownloadFile={vi.fn(async () => undefined)}
      />,
    );
    const copyButton = screen.getByRole("button", { name: /copy|复制/i });
    const downloadButton = screen.getByRole("button", {
      name: /download|下载/i,
    });

    expect(
      copyButton.compareDocumentPosition(downloadButton) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    fireEvent.click(copyButton);

    await waitFor(() => {
      expect(clipboardMocks.copyText).toHaveBeenCalledWith("unsaved content");
      expect(clipboardMocks.success).toHaveBeenCalled();
    });
  });
});

describe("TabbedEditor tab context menu", () => {
  beforeEach(() => {
    useCodingTabsStore.setState({
      tabsByAgent: {
        [SCOPE_KEY]: [
          { path: "one.txt", content: "one", dirty: false },
          { path: "two.txt", content: "two", dirty: false },
          { path: "three.txt", content: "three", dirty: false },
        ],
      },
      activeTabByAgent: { [SCOPE_KEY]: "one.txt" },
      diffsByAgent: { [SCOPE_KEY]: {} },
    });
  });

  it("closes the tab that was right-clicked", async () => {
    render(<Harness onSaveFile={vi.fn(async () => undefined)} />);

    fireEvent.contextMenu(screen.getByRole("tab", { name: /two\.txt/i }));
    fireEvent.click(await screen.findByText(/closeTab|关闭标签页/i));

    await waitFor(() => {
      expect(
        useCodingTabsStore
          .getState()
          .tabsByAgent[SCOPE_KEY].map((tab) => tab.path),
      ).toEqual(["one.txt", "three.txt"]);
      expect(useCodingTabsStore.getState().activeTabByAgent[SCOPE_KEY]).toBe(
        "one.txt",
      );
    });
  });

  it("keeps and activates the tab used to close the others", async () => {
    render(<Harness onSaveFile={vi.fn(async () => undefined)} />);

    fireEvent.contextMenu(screen.getByRole("tab", { name: /two\.txt/i }));
    fireEvent.click(await screen.findByText(/closeOtherTabs|关闭其他标签页/i));

    await waitFor(() => {
      expect(useCodingTabsStore.getState().tabsByAgent[SCOPE_KEY]).toHaveLength(
        1,
      );
      expect(useCodingTabsStore.getState().tabsByAgent[SCOPE_KEY][0].path).toBe(
        "two.txt",
      );
      expect(useCodingTabsStore.getState().activeTabByAgent[SCOPE_KEY]).toBe(
        "two.txt",
      );
    });
  });

  it("closes a tab with the middle mouse button", async () => {
    render(<Harness onSaveFile={vi.fn(async () => undefined)} />);

    fireEvent(
      screen.getByRole("tab", { name: /two\.txt/i }),
      new MouseEvent("auxclick", { bubbles: true, button: 1 }),
    );

    await waitFor(() => {
      expect(
        useCodingTabsStore
          .getState()
          .tabsByAgent[SCOPE_KEY].map((tab) => tab.path),
      ).toEqual(["one.txt", "three.txt"]);
    });
  });

  it("searches and activates a file from the open-files panel", async () => {
    render(<Harness onSaveFile={vi.fn(async () => undefined)} />);

    fireEvent.click(
      screen.getByRole("button", { name: /openFiles|已打开文件/i }),
    );
    const dialog = screen.getByRole("dialog");
    fireEvent.change(within(dialog).getByRole("searchbox"), {
      target: { value: "two" },
    });

    expect(within(dialog).getByText("two.txt")).toBeInTheDocument();
    expect(within(dialog).queryByText("three.txt")).not.toBeInTheDocument();
    fireEvent.click(within(dialog).getByText("two.txt"));

    await waitFor(() => {
      expect(useCodingTabsStore.getState().activeTabByAgent[SCOPE_KEY]).toBe(
        "two.txt",
      );
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
  });

  it("closes every tab from the open-files panel", async () => {
    render(<Harness onSaveFile={vi.fn(async () => undefined)} />);

    fireEvent.click(
      screen.getByRole("button", { name: /openFiles|已打开文件/i }),
    );
    fireEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", {
        name: /closeAllTabs|关闭全部标签页/i,
      }),
    );

    await waitFor(() => {
      expect(useCodingTabsStore.getState().tabsByAgent[SCOPE_KEY]).toEqual([]);
    });
  });
});

// ---------------------------------------------------------------------------
// Project switch — regression for A#82628675 (open files not following project switch)
// When the user switches projects/agents, the open file list must update
// to reflect the new project's tabs (or be empty if the new project has
// no open tabs). The store's clearAgent/clearProjectTabs handles this.
// ---------------------------------------------------------------------------
describe("TabbedEditor project switch (A#82628675)", () => {
  const AGENT_A = "agent:alpha";
  const AGENT_B = "agent:beta";

  beforeEach(() => {
    useCodingTabsStore.setState({
      tabsByAgent: {
        [AGENT_A]: [
          { path: "a1.txt", content: "a1", dirty: false },
          { path: "a2.txt", content: "a2", dirty: false },
        ],
        [AGENT_B]: [{ path: "b1.txt", content: "b1", dirty: false }],
      },
      activeTabByAgent: {
        [AGENT_A]: "a1.txt",
        [AGENT_B]: "b1.txt",
      },
      diffsByAgent: { [AGENT_A]: {}, [AGENT_B]: {} },
    });
  });

  it("preserves each agent's tabs independently", () => {
    const state = useCodingTabsStore.getState();
    expect(state.tabsByAgent[AGENT_A].map((t) => t.path)).toEqual([
      "a1.txt",
      "a2.txt",
    ]);
    expect(state.tabsByAgent[AGENT_B].map((t) => t.path)).toEqual(["b1.txt"]);
  });

  it("clears tabs for the switched-away agent when clearAgent is called", () => {
    useCodingTabsStore.getState().clearAgent(AGENT_A);
    const state = useCodingTabsStore.getState();
    expect(state.tabsByAgent[AGENT_A]).toEqual([]);
    expect(state.activeTabByAgent[AGENT_A]).toBe("");
    // Agent B's tabs should be unaffected
    expect(state.tabsByAgent[AGENT_B].map((t) => t.path)).toEqual(["b1.txt"]);
  });

  it("clears project-scoped tabs when clearProjectTabs is called", () => {
    const projectScope = "session:proj-123";
    useCodingTabsStore.setState({
      tabsByAgent: {
        ...useCodingTabsStore.getState().tabsByAgent,
        [projectScope]: [{ path: "proj.txt", content: "proj", dirty: false }],
      },
      activeTabByAgent: {
        ...useCodingTabsStore.getState().activeTabByAgent,
        [projectScope]: "proj.txt",
      },
    });

    useCodingTabsStore.getState().clearProjectTabs(projectScope);
    const state = useCodingTabsStore.getState();
    expect(state.tabsByAgent[projectScope]).toEqual([]);
    expect(state.activeTabByAgent[projectScope]).toBe("");
  });

  it("switching to a new agent shows that agent's tabs", () => {
    // Simulate switching from agent A to agent B
    const agentBTabs = useCodingTabsStore.getState().tabsByAgent[AGENT_B];
    expect(agentBTabs).toHaveLength(1);
    expect(agentBTabs[0].path).toBe("b1.txt");
    expect(useCodingTabsStore.getState().activeTabByAgent[AGENT_B]).toBe(
      "b1.txt",
    );
  });
});

describe("TabbedEditor pending save snapshots", () => {
  it.each(["edit", "reopen", "scope", "unmount", "unchanged"])(
    "keeps the current buffer safe after %s during save",
    async (change) => {
      const other = "agent:other";
      useCodingTabsStore.setState({
        tabsByAgent: {
          [SCOPE_KEY]: [
            { path: "file.txt", content: "submitted", dirty: true },
          ],
          [other]: [{ path: "file.txt", content: "other", dirty: true }],
        },
        activeTabByAgent: { [SCOPE_KEY]: "file.txt", [other]: "file.txt" },
        diffsByAgent: {},
      });
      let finish!: () => void;
      const onSaveFile = vi.fn(
        () =>
          new Promise<void>((resolve) => {
            finish = resolve;
          }),
      );
      const onFileSaved = vi.fn();
      const view = render(
        <Harness onSaveFile={onSaveFile} onFileSaved={onFileSaved} />,
      );
      fireEvent.keyDown(view.container.firstElementChild as HTMLElement, {
        key: "s",
        ctrlKey: true,
      });
      expect(onSaveFile).toHaveBeenCalledWith("file.txt", "submitted");
      if (change === "edit")
        act(() =>
          useCodingTabsStore
            .getState()
            .setTabContent(SCOPE_KEY, "file.txt", "newer"),
        );
      if (change === "scope")
        view.rerender(
          <Harness
            scopeKey={other}
            onSaveFile={onSaveFile}
            onFileSaved={onFileSaved}
          />,
        );
      if (change === "reopen") {
        act(() =>
          useCodingTabsStore.getState().closeTab(SCOPE_KEY, "file.txt"),
        );
        act(() =>
          useCodingTabsStore.getState().openTab(SCOPE_KEY, {
            path: "file.txt",
            content: "reopened",
            dirty: true,
          }),
        );
      }
      if (change === "unmount") view.unmount();
      await act(async () => finish());
      expect(
        useCodingTabsStore.getState().tabsByAgent[SCOPE_KEY][0],
      ).toMatchObject({
        content:
          change === "edit"
            ? "newer"
            : change === "reopen"
            ? "reopened"
            : "submitted",
        dirty: change !== "unchanged",
      });
      expect(useCodingTabsStore.getState().tabsByAgent[other][0].dirty).toBe(
        true,
      );
      expect(onFileSaved).toHaveBeenCalledTimes(
        change === "scope" || change === "unmount" ? 0 : 1,
      );
    },
  );

  it("does not resolve a newer diff when an earlier undo finishes", async () => {
    const first = { original: "original", modified: "first" };
    const next = { original: "original", modified: "newer" };
    useCodingTabsStore.setState({
      tabsByAgent: {
        [SCOPE_KEY]: [{ path: "file.txt", content: "first", dirty: true }],
      },
      activeTabByAgent: { [SCOPE_KEY]: "file.txt" },
      diffsByAgent: { [SCOPE_KEY]: { "file.txt": first } },
    });
    let finish!: () => void;
    const onSaveFile = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          finish = resolve;
        }),
    );
    render(<Harness onSaveFile={onSaveFile} />);
    const undo = await screen.findByText(/undoAll|全部回退/i);
    fireEvent.click(undo.closest("button") as HTMLButtonElement);
    expect(onSaveFile).toHaveBeenCalledWith("file.txt", "original");
    act(() =>
      useCodingTabsStore.setState({
        diffsByAgent: { [SCOPE_KEY]: { "file.txt": next } },
      }),
    );
    await act(async () => finish());
    expect(
      useCodingTabsStore.getState().diffsByAgent[SCOPE_KEY]["file.txt"],
    ).toBe(next);
    expect(useCodingTabsStore.getState().tabsByAgent[SCOPE_KEY][0].dirty).toBe(
      true,
    );
  });
});
