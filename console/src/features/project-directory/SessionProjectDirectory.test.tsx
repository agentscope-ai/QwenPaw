import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { renderWithProviders } from "@/test/common_setup";
import SessionProjectDirectory from "./SessionProjectDirectory";
import {
  getPendingProjectDirs,
  migratePendingProjectDirectory,
  setPendingProjectDirectory,
} from "./pendingProjectDirectory";
import { notifyProjectDirectoryChanged } from "./projectDirectoryChangeEvent";

const {
  mockBrowseDirs,
  mockCreateDirectory,
  mockGetSessionDirectory,
  mockGetAgentDirs,
  mockSetAgentDirs,
  mockClearAgentDirs,
  mockUseIsMobile,
  mockListProjects,
  mockSetSessionDirectory,
  mockClearProjectDirs,
  mockGetChatDirectory,
  mockGetProjectDirs,
  mockSetProjectDirs,
} = vi.hoisted(() => ({
  mockBrowseDirs: vi.fn(),
  mockCreateDirectory: vi.fn(),
  mockGetSessionDirectory: vi.fn(),
  mockGetAgentDirs: vi.fn(),
  mockSetAgentDirs: vi.fn(),
  mockClearAgentDirs: vi.fn(),
  mockUseIsMobile: vi.fn(() => false),
  mockListProjects: vi.fn(),
  mockSetSessionDirectory: vi.fn(),
  mockClearProjectDirs: vi.fn(),
  mockGetChatDirectory: vi.fn(),
  mockGetProjectDirs: vi.fn(),
  mockSetProjectDirs: vi.fn(),
}));

vi.mock("../../api/modules/projectDirectory", () => ({
  projectDirectoryApi: {
    browseDirs: mockBrowseDirs,
    createDirectory: mockCreateDirectory,
    get: mockGetSessionDirectory,
    getDirs: mockGetAgentDirs,
    setDirs: mockSetAgentDirs,
    clearDirs: mockClearAgentDirs,
    list: mockListProjects,
    set: mockSetSessionDirectory,
  },
}));

vi.mock("../../api/modules/chatProjectDirectory", () => ({
  chatProjectDirectoryApi: {
    clearProjectDirs: mockClearProjectDirs,
    get: mockGetChatDirectory,
    getProjectDirs: mockGetProjectDirs,
    setProjectDirs: mockSetProjectDirs,
  },
}));

vi.mock("../../hooks/useIsMobile", () => ({
  useIsMobile: mockUseIsMobile,
}));

// The single-path picker these tests drive (path field, clear button,
// recent-project selection, Apply) lives on AGENT scope. Session scope
// binds an ordered list of directories; its own direct path input shares the
// queued path with the picker (see the session scope suite below).
const scope = { kind: "agent" as const, agentId: "default" };

const projects = [
  {
    path: "/projects/agentscope",
    name: "agentscope",
    is_git: true,
    is_active: true,
  },
  {
    path: "/projects/runtime",
    name: "runtime",
    is_git: true,
    is_active: false,
  },
];

describe("SessionProjectDirectory", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockUseIsMobile.mockReturnValue(false);
    mockGetSessionDirectory.mockResolvedValue({
      path: "/projects/agentscope",
      name: "agentscope",
      is_workspace_default: false,
      exists: true,
    });
    mockListProjects.mockResolvedValue(projects);
    mockBrowseDirs.mockResolvedValue({
      current: "/projects",
      parent: "/",
      dirs: [{ name: "custom", path: "/projects/custom" }],
    });
    mockCreateDirectory.mockResolvedValue({
      name: "reports",
      path: "/projects/reports",
    });
  });

  const openPanel = async (user: ReturnType<typeof userEvent.setup>) =>
    user.click(
      await screen.findByRole("button", {
        name: "projectDirectory.agentTitle",
      }),
    );

  it("lets a failed initial directory read recover without a new chat", async () => {
    mockGetSessionDirectory.mockRejectedValueOnce(new Error("offline"));
    renderWithProviders(<SessionProjectDirectory scope={scope} />);
    const button = await screen.findByRole("button", {
      name: "projectDirectory.agentTitle",
    });
    await waitFor(() =>
      expect(button).toHaveAttribute("title", "common.retry"),
    );
    expect(button.querySelector(".lucide-loader-circle")).toBeNull();
    await userEvent.click(button);
    await waitFor(() =>
      expect(mockGetSessionDirectory).toHaveBeenCalledTimes(2),
    );
    await waitFor(() =>
      expect(button).not.toHaveAttribute("title", "common.retry"),
    );
  });

  it("renders a single icon trigger in compact mode", async () => {
    renderWithProviders(
      <SessionProjectDirectory
        className="mobile-control"
        compact
        scope={scope}
      />,
    );

    const trigger = await screen.findByRole("button", {
      name: "projectDirectory.agentTitle",
    });
    expect(trigger).toHaveClass("mobile-control");
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(trigger.querySelectorAll("svg")).toHaveLength(1);
    expect(trigger).not.toHaveTextContent("agentscope");
  });

  it("uses a bottom drawer on mobile without a path tooltip", async () => {
    mockUseIsMobile.mockReturnValue(true);
    const user = userEvent.setup();
    renderWithProviders(<SessionProjectDirectory compact scope={scope} />);

    const trigger = await screen.findByRole("button", {
      name: "projectDirectory.agentTitle",
    });
    await user.hover(trigger);
    expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();

    await user.click(trigger);

    expect(
      await screen.findByRole("dialog", {
        name: "projectDirectory.agentTitle",
      }),
    ).toBeInTheDocument();
    expect(trigger).toHaveAttribute("aria-expanded", "true");
    expect(
      document.querySelector(".ant-popover, .qwenpaw-popover"),
    ).not.toBeInTheDocument();
    expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();

    await user.click(
      screen.getByRole("button", {
        name: "common.close",
      }),
    );

    await waitFor(() => {
      expect(trigger).toHaveAttribute("aria-expanded", "false");
    });
  });

  it("shows a removable path chip for a selected recent project", async () => {
    const user = userEvent.setup();
    renderWithProviders(<SessionProjectDirectory scope={scope} />);

    await openPanel(user);

    const clearButton = await screen.findByRole("button", {
      name: "projectDirectory.clearSelection",
    });
    expect(
      document.querySelector(".ant-popover-placement-rightTop"),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /agentscope/ })).toHaveAttribute(
      "aria-pressed",
      "true",
    );

    await user.click(clearButton);

    expect(
      screen.getByPlaceholderText("projectDirectory.pathPlaceholder"),
    ).toHaveValue("");
    expect(screen.getByRole("button", { name: /agentscope/ })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
  });

  it("clears the recent selection when a browsed directory is chosen", async () => {
    const user = userEvent.setup();
    renderWithProviders(<SessionProjectDirectory scope={scope} />);

    await openPanel(user);
    await user.click(await screen.findByRole("button", { name: /custom/ }));

    expect(
      screen.getByPlaceholderText("projectDirectory.pathPlaceholder"),
    ).toHaveValue("/projects/custom");
    expect(screen.getByRole("button", { name: /agentscope/ })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
  });

  it("enters a folder with its arrow without selecting or saving it", async () => {
    const user = userEvent.setup();
    renderWithProviders(<SessionProjectDirectory scope={scope} />);
    await openPanel(user);
    await user.click(
      await screen.findByRole("button", {
        name: "projectDirectory.openDirectory",
      }),
    );
    expect(mockBrowseDirs).toHaveBeenLastCalledWith(
      "/projects/custom",
      false,
      "default",
    );
    expect(screen.getByRole("button", { name: /agentscope/ })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(mockSetSessionDirectory).not.toHaveBeenCalled();
  });

  it("jumps to an ancestor without changing the selected workspace", async () => {
    const user = userEvent.setup();
    renderWithProviders(<SessionProjectDirectory scope={scope} />);
    await openPanel(user);
    await user.click(await screen.findByRole("button", { name: "/" }));
    expect(mockBrowseDirs).toHaveBeenLastCalledWith("/", false, "default");
    expect(mockSetSessionDirectory).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: /agentscope/ })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("creates a folder in the browsed directory and selects it", async () => {
    const user = userEvent.setup();
    const release = vi.fn();
    const beginMutation = vi.fn(() => release);
    renderWithProviders(
      <SessionProjectDirectory scope={scope} beginMutation={beginMutation} />,
    );

    await openPanel(user);
    await user.click(
      await screen.findByRole("button", {
        name: "projectDirectory.createDirectory",
      }),
    );
    const folderName = screen.getByPlaceholderText(
      "projectDirectory.directoryNamePlaceholder",
    );
    await user.type(folderName, "reports");
    await user.click(
      within(
        folderName.closest("[class*='createDirectoryForm']") as HTMLElement,
      ).getByRole("button", { name: "projectDirectory.createDirectory" }),
    );

    await waitFor(() => {
      expect(mockCreateDirectory).toHaveBeenCalledWith(
        "/projects",
        "reports",
        "default",
      );
      expect(
        screen.getByPlaceholderText("projectDirectory.pathPlaceholder"),
      ).toHaveValue("/projects/reports");
    });
    expect(mockBrowseDirs).toHaveBeenLastCalledWith(
      "/projects",
      false,
      "default",
    );
    expect(beginMutation).toHaveBeenCalledTimes(1);
    expect(release).toHaveBeenCalledTimes(1);
  });

  it("uses Apply as the only confirmation after directory navigation", async () => {
    const user = userEvent.setup();
    renderWithProviders(<SessionProjectDirectory scope={scope} />);

    await openPanel(user);
    await user.click(
      await screen.findByRole("button", {
        name: "projectDirectory.parentDirectory",
      }),
    );

    await waitFor(() => {
      expect(
        screen.getByPlaceholderText("projectDirectory.pathPlaceholder"),
      ).toHaveValue("/projects");
    });
    expect(
      screen.queryByText("projectDirectory.chooseCurrentDirectory"),
    ).not.toBeInTheDocument();
  });

  it("does not restore a stale recent selection after manual editing", async () => {
    const user = userEvent.setup();
    let resolveProjects: (value: typeof projects) => void = () => undefined;
    mockListProjects.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveProjects = resolve;
        }),
    );
    renderWithProviders(<SessionProjectDirectory scope={scope} />);

    await openPanel(user);
    const input = await screen.findByPlaceholderText(
      "projectDirectory.pathPlaceholder",
    );
    await user.clear(input);
    await user.type(input, "/projects/manual");
    act(() => resolveProjects(projects));

    await waitFor(() => {
      expect(input).toHaveValue("/projects/manual");
      expect(
        screen.getByRole("button", { name: /agentscope/ }),
      ).toHaveAttribute("aria-pressed", "false");
    });
  });

  it("re-browses the current directory when hidden folders are toggled", async () => {
    const user = userEvent.setup();
    renderWithProviders(<SessionProjectDirectory scope={scope} />);

    await openPanel(user);
    await waitFor(() => {
      // Opens on the home directory, not inside the current project.
      expect(mockBrowseDirs).toHaveBeenCalledWith("~", false, "default");
    });

    await user.click(
      screen.getByRole("button", {
        name: "codingMode.openDirHiddenFolders",
      }),
    );

    await waitFor(() => {
      expect(mockBrowseDirs).toHaveBeenLastCalledWith(
        "/projects",
        true,
        "default",
      );
    });
    expect(screen.getByRole("button", { name: /agentscope/ })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("discards stale browse responses when toggle completes out of order", async () => {
    const user = userEvent.setup();

    // We will control resolve order manually.
    const resolvers: Array<{
      resolve: (v: {
        current: string;
        parent: string;
        dirs: { name: string; path: string }[];
      }) => void;
      showHidden: boolean;
    }> = [];
    mockBrowseDirs.mockImplementation(
      (_path: string | undefined, showHidden: boolean) =>
        new Promise((resolve) => {
          resolvers.push({
            resolve: resolve as never,
            showHidden,
          });
        }),
    );

    renderWithProviders(<SessionProjectDirectory scope={scope} />);

    await openPanel(user);

    // Wait for the initial browse request (show_hidden=false).
    await waitFor(() => {
      expect(resolvers.length).toBeGreaterThanOrEqual(1);
    });

    // Toggle hidden ON → second request (show_hidden=true).
    await user.click(
      screen.getByRole("button", {
        name: "codingMode.openDirHiddenFolders",
      }),
    );

    await waitFor(() => {
      expect(resolvers.length).toBeGreaterThanOrEqual(2);
    });

    // Resolve in REVERSE order: true first, then false.
    const trueReq = resolvers.find((r) => r.showHidden)!;
    const falseReq = resolvers.find((r) => !r.showHidden)!;

    act(() => {
      trueReq.resolve({
        current: "/projects",
        parent: "/",
        dirs: [
          { name: ".secret", path: "/projects/.secret" },
          { name: "custom", path: "/projects/custom" },
        ],
      });
    });

    // After the newer (true) response resolves, .secret should be visible.
    await waitFor(() => {
      expect(screen.getByText(".secret")).toBeInTheDocument();
    });

    // Now resolve the stale false request.
    act(() => {
      falseReq.resolve({
        current: "/projects",
        parent: "/",
        dirs: [{ name: "custom", path: "/projects/custom" }],
      });
    });

    // The stale response must NOT overwrite the newer result.
    // The toggle button should still show pressed=true and .secret should remain.
    expect(
      screen.getByRole("button", { name: "codingMode.openDirHiddenFolders" }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByText(".secret")).toBeInTheDocument();
  });

  it("applies the path that owns the visible selection state", async () => {
    const user = userEvent.setup();
    mockSetSessionDirectory.mockResolvedValue({
      path: "/projects/runtime",
      name: "runtime",
      is_workspace_default: false,
      exists: true,
    });
    renderWithProviders(<SessionProjectDirectory scope={scope} />);

    await openPanel(user);
    await user.click(await screen.findByRole("button", { name: /runtime/ }));
    await user.click(screen.getByRole("button", { name: "common.apply" }));

    await waitFor(() => {
      expect(mockSetSessionDirectory).toHaveBeenCalledWith(
        "/projects/runtime",
        "default",
      );
    });
  });

  it("does not show the new-task default checkbox in Agent scope", async () => {
    const user = userEvent.setup();
    renderWithProviders(<SessionProjectDirectory scope={scope} />);

    await openPanel(user);

    expect(
      screen.queryByRole("checkbox", {
        name: "projectDirectory.syncAsAgentDefault",
      }),
    ).not.toBeInTheDocument();
  });
});

describe("SessionProjectDirectory new-task Agent default", () => {
  const newSessionScope = {
    kind: "session" as const,
    agentId: "default",
    sessionId: "new-session",
  };

  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();
    mockUseIsMobile.mockReturnValue(false);
    mockGetSessionDirectory.mockResolvedValue({
      path: "/projects/default",
      name: "default",
      is_workspace_default: false,
      exists: true,
    });
    mockSetSessionDirectory.mockResolvedValue({
      path: "/projects/default",
      name: "default",
      is_workspace_default: false,
      exists: true,
    });
    mockGetAgentDirs.mockResolvedValue({
      project_dirs: [
        {
          path: "/projects/default",
          label: null,
          exists: true,
          nested_with: null,
          is_workspace: false,
        },
      ],
      source: "agent",
      workspace_dir: "/projects/workspace",
    });
    mockSetAgentDirs.mockImplementation(
      async (entries: { path: string; label?: string | null }[]) => ({
        project_dirs: entries.map((entry) => ({
          path: entry.path,
          label: entry.label ?? null,
          exists: true,
          nested_with: null,
          is_workspace: false,
        })),
        source: "agent",
        workspace_dir: "/projects/workspace",
      }),
    );
    mockListProjects.mockResolvedValue([]);
    mockBrowseDirs.mockResolvedValue({
      current: "/projects",
      parent: "/",
      dirs: [{ name: "extra", path: "/projects/extra" }],
    });
  });

  const openNewSessionPanel = async (
    user: ReturnType<typeof userEvent.setup>,
  ) =>
    user.click(
      await screen.findByRole("button", {
        name: "projectDirectory.sessionTitle",
      }),
    );

  it("shows the checkbox for a new task", async () => {
    const user = userEvent.setup();
    renderWithProviders(<SessionProjectDirectory scope={newSessionScope} />);

    await openNewSessionPanel(user);

    expect(
      await screen.findByRole("checkbox", {
        name: "projectDirectory.syncAsAgentDefault",
      }),
    ).not.toBeChecked();
  });

  it("keeps the selected directory while the first message persists it", async () => {
    setPendingProjectDirectory("default", "new-session", [
      { path: "/projects/custom", label: null },
    ]);
    mockGetProjectDirs.mockResolvedValue({
      project_dirs: [],
      source: "workspace_fallback",
      agent_project_dir: null,
    });
    mockGetChatDirectory.mockResolvedValue({
      project_dir: "/projects/workspace",
      source: "workspace_fallback",
      exists: true,
      agent_project_dir: null,
    });
    const { rerender } = renderWithProviders(
      <SessionProjectDirectory scope={newSessionScope} />,
    );
    const trigger = await screen.findByRole("button", {
      name: "projectDirectory.sessionTitle",
    });
    await waitFor(() => expect(trigger).toHaveTextContent("custom"));

    const createdScope = {
      ...newSessionScope,
      sessionId: "created-chat",
      chatId: "created-chat",
    };
    migratePendingProjectDirectory("default", "new-session", "created-chat");
    rerender(<SessionProjectDirectory scope={createdScope} />);
    await act(async () => {});

    expect(trigger).toHaveTextContent("custom");
    expect(mockGetProjectDirs).not.toHaveBeenCalled();

    mockGetProjectDirs.mockResolvedValue({
      project_dirs: [
        {
          path: "/projects/custom",
          label: null,
          exists: true,
          nested_with: null,
          is_workspace: false,
        },
      ],
      source: "session",
      agent_project_dir: null,
    });
    act(() => {
      setPendingProjectDirectory("default", "created-chat", null);
      notifyProjectDirectoryChanged(createdScope, { preserveTabs: true });
    });

    await waitFor(() =>
      expect(mockGetProjectDirs).toHaveBeenCalledWith(
        "created-chat",
        "default",
      ),
    );
    expect(trigger).toHaveTextContent("custom");
    expect(trigger).toHaveTextContent("projectDirectory.sessionSource");
  });

  it("ignores an older default lookup after a directory is selected", async () => {
    let resolveDefault!: (value: unknown) => void;
    mockGetAgentDirs.mockReturnValueOnce(
      new Promise((resolve) => {
        resolveDefault = resolve;
      }),
    );
    const user = userEvent.setup();
    renderWithProviders(<SessionProjectDirectory scope={newSessionScope} />);
    await openNewSessionPanel(user);
    await user.type(
      await screen.findByPlaceholderText("projectDirectory.pathPlaceholder"),
      "/projects/custom",
    );
    await user.click(screen.getByRole("button", { name: "common.apply" }));
    const trigger = screen.getByRole("button", {
      name: "projectDirectory.sessionTitle",
    });
    await waitFor(() => expect(trigger).toHaveTextContent("custom"));

    await act(async () => {
      resolveDefault({
        project_dirs: [],
        source: "workspace_fallback",
        workspace_dir: "/projects/workspace",
      });
    });

    expect(trigger).toHaveTextContent("custom");
    expect(trigger).toHaveTextContent("projectDirectory.sessionSource");
  });

  it.each([
    {
      source: "agent" as const,
      response: {
        project_dirs: [
          {
            path: "/projects/default",
            label: null,
            exists: true,
            nested_with: null,
            is_workspace: false,
          },
        ],
        source: "agent",
        workspace_dir: "/projects/workspace",
      },
      expectedDefault: "/projects/default",
    },
    {
      source: "workspace_fallback" as const,
      response: {
        project_dirs: [],
        source: "workspace_fallback",
        workspace_dir: "/projects/workspace",
      },
      expectedDefault: "/projects/workspace",
    },
  ])(
    "merges a directory added during new-session retry ($source) and keeps it primary",
    async ({ response, expectedDefault }) => {
      let resolveRetry!: (value: unknown) => void;
      mockGetAgentDirs
        .mockRejectedValueOnce(new Error("offline"))
        .mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              resolveRetry = resolve;
            }),
        );
      const user = userEvent.setup();
      renderWithProviders(<SessionProjectDirectory scope={newSessionScope} />);

      await user.click(await screen.findByTitle("common.retry"));
      expect(mockGetAgentDirs).toHaveBeenCalledTimes(2);

      await user.type(
        await screen.findByPlaceholderText("projectDirectory.pathPlaceholder"),
        "/home/demo",
      );
      await user.click(
        screen.getByRole("button", { name: "projectDirectory.add" }),
      );

      await act(async () => {
        resolveRetry(response);
      });

      const rows = await screen.findAllByRole("listitem");
      expect(rows).toHaveLength(2);
      expect(within(rows[0]).getByTitle("/home/demo")).toBeInTheDocument();
      expect(rows[0]).toHaveAttribute("data-primary", "true");
      expect(within(rows[1]).getByTitle(expectedDefault)).toBeInTheDocument();

      await user.click(screen.getByRole("button", { name: "common.apply" }));
      await waitFor(() => {
        expect(getPendingProjectDirs("default", "new-session")).toEqual({
          dirs: [
            { path: "/home/demo", label: null },
            { path: expectedDefault, label: null },
          ],
        });
      });
    },
  );

  it("merges a directory added while the initial new-session lookup is still loading", async () => {
    let resolveInitial!: (value: unknown) => void;
    mockGetAgentDirs.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveInitial = resolve;
        }),
    );
    const user = userEvent.setup();
    renderWithProviders(<SessionProjectDirectory scope={newSessionScope} />);

    await openNewSessionPanel(user);
    await user.type(
      await screen.findByPlaceholderText("projectDirectory.pathPlaceholder"),
      "/home/demo",
    );
    await user.click(
      screen.getByRole("button", { name: "projectDirectory.add" }),
    );

    await act(async () => {
      resolveInitial({
        project_dirs: [
          {
            path: "/projects/default",
            label: null,
            exists: true,
            nested_with: null,
            is_workspace: false,
          },
        ],
        source: "agent",
        workspace_dir: "/projects/workspace",
      });
    });

    const rows = await screen.findAllByRole("listitem");
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByTitle("/home/demo")).toBeInTheDocument();
    expect(within(rows[1]).getByTitle("/projects/default")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "common.apply" }));
    await waitFor(() => {
      expect(getPendingProjectDirs("default", "new-session")).toEqual({
        dirs: [
          { path: "/home/demo", label: null },
          { path: "/projects/default", label: null },
        ],
      });
    });
  });

  it("deduplicates when retry returns the same path added during retry", async () => {
    let resolveRetry!: (value: unknown) => void;
    mockGetAgentDirs
      .mockRejectedValueOnce(new Error("offline"))
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveRetry = resolve;
          }),
      );
    const user = userEvent.setup();
    renderWithProviders(<SessionProjectDirectory scope={newSessionScope} />);

    await user.click(await screen.findByTitle("common.retry"));
    await user.type(
      await screen.findByPlaceholderText("projectDirectory.pathPlaceholder"),
      "/home/demo",
    );
    await user.click(
      screen.getByRole("button", { name: "projectDirectory.add" }),
    );

    await act(async () => {
      resolveRetry({
        project_dirs: [
          {
            path: "/home/demo",
            label: null,
            exists: true,
            nested_with: null,
            is_workspace: false,
          },
        ],
        source: "agent",
        workspace_dir: "/projects/workspace",
      });
    });

    const rows = await screen.findAllByRole("listitem");
    expect(rows).toHaveLength(1);
    expect(within(rows[0]).getByTitle("/home/demo")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "common.apply" }));
    await waitFor(() => {
      expect(getPendingProjectDirs("default", "new-session")).toEqual({
        dirs: [{ path: "/home/demo", label: null }],
      });
    });
  });

  it("discards merged retry edits when the panel is dismissed without applying", async () => {
    let resolveRetry!: (value: unknown) => void;
    mockGetAgentDirs
      .mockRejectedValueOnce(new Error("offline"))
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveRetry = resolve;
          }),
      );
    const user = userEvent.setup();
    renderWithProviders(<SessionProjectDirectory scope={newSessionScope} />);

    await user.click(await screen.findByTitle("common.retry"));
    await user.type(
      await screen.findByPlaceholderText("projectDirectory.pathPlaceholder"),
      "/home/demo",
    );
    await user.click(
      screen.getByRole("button", { name: "projectDirectory.add" }),
    );

    await act(async () => {
      resolveRetry({
        project_dirs: [
          {
            path: "/projects/default",
            label: null,
            exists: true,
            nested_with: null,
            is_workspace: false,
          },
        ],
        source: "agent",
        workspace_dir: "/projects/workspace",
      });
    });
    expect(await screen.findAllByRole("listitem")).toHaveLength(2);

    await openNewSessionPanel(user);
    expect(getPendingProjectDirs("default", "new-session")).toBeNull();

    await openNewSessionPanel(user);
    await waitFor(() => {
      const lists = screen.getAllByRole("list");
      const activeList = lists[lists.length - 1];
      const rows = within(activeList).getAllByRole("listitem");
      expect(rows).toHaveLength(1);
      expect(
        within(rows[0]).getByTitle("/projects/default"),
      ).toBeInTheDocument();
    });
  });

  it("does not carry unsaved edits across a scope change", async () => {
    const user = userEvent.setup();
    const { rerender } = renderWithProviders(
      <SessionProjectDirectory scope={newSessionScope} inline />,
    );
    await screen.findByTitle("/projects/default");
    await user.type(
      screen.getByPlaceholderText("projectDirectory.pathPlaceholder"),
      "/home/demo",
    );
    await user.click(
      screen.getByRole("button", { name: "projectDirectory.add" }),
    );
    expect(screen.getAllByRole("listitem")).toHaveLength(2);

    rerender(
      <SessionProjectDirectory
        scope={{ ...newSessionScope, sessionId: "other-session" }}
        inline
      />,
    );

    await waitFor(() => {
      const rows = screen.getAllByRole("listitem");
      expect(rows).toHaveLength(1);
      expect(
        within(rows[0]).getByTitle("/projects/default"),
      ).toBeInTheDocument();
    });
  });

  it("keeps the Agent default unchanged when the checkbox is unchecked", async () => {
    const user = userEvent.setup();
    renderWithProviders(<SessionProjectDirectory scope={newSessionScope} />);

    await openNewSessionPanel(user);
    await user.click(screen.getByRole("button", { name: "common.apply" }));

    await waitFor(() => {
      expect(getPendingProjectDirs("default", "new-session")).toEqual({
        dirs: [{ path: "/projects/default", label: null }],
      });
    });
    expect(mockSetAgentDirs).not.toHaveBeenCalled();
  });

  it("updates the Agent default and keeps the new task directory when checked", async () => {
    const user = userEvent.setup();
    renderWithProviders(<SessionProjectDirectory scope={newSessionScope} />);

    await openNewSessionPanel(user);
    await user.click(await screen.findByRole("button", { name: "extra" }));
    await user.click(
      screen.getByRole("button", { name: "projectDirectory.add" }),
    );
    await user.click(
      await screen.findByRole("checkbox", {
        name: "projectDirectory.syncAsAgentDefault",
      }),
    );
    await user.click(screen.getByRole("button", { name: "common.apply" }));

    await waitFor(() => {
      expect(mockSetAgentDirs).toHaveBeenCalledWith(
        [
          { path: "/projects/default", label: null },
          { path: "/projects/extra", label: null },
        ],
        "default",
      );
      expect(getPendingProjectDirs("default", "new-session")).toEqual({
        dirs: [
          { path: "/projects/default", label: null },
          { path: "/projects/extra", label: null },
        ],
      });
    });
  });

  it("edits the Agent default list directly in configuration scope", async () => {
    const user = userEvent.setup();
    renderWithProviders(
      <SessionProjectDirectory
        scope={{ kind: "agent", agentId: "default" }}
        multiAgentDefault
      />,
    );
    await user.click(
      await screen.findByRole("button", {
        name: "projectDirectory.agentTitle",
      }),
    );
    await user.click(await screen.findByRole("button", { name: "extra" }));
    await user.click(
      screen.getByRole("button", { name: "projectDirectory.add" }),
    );
    await user.click(screen.getByRole("button", { name: "common.apply" }));
    await waitFor(() => {
      expect(mockSetAgentDirs).toHaveBeenCalledWith(
        [
          { path: "/projects/default", label: null },
          { path: "/projects/extra", label: null },
        ],
        "default",
      );
    });
  });

  it("consults beforeChange with the list it is about to save", async () => {
    const user = userEvent.setup();
    const order: string[] = [];
    let finish!: () => void;
    const pending = new Promise<void>((resolve) => {
      finish = resolve;
    });
    const release = vi.fn();
    const beginMutation = vi.fn(() => release);
    const beforeChange = vi.fn(
      async (next?: Array<{ path: string }>): Promise<boolean> => {
        order.push(`before ${next?.map((e) => e.path).join("+") ?? "none"}`);
        return true;
      },
    );
    mockSetAgentDirs.mockImplementationOnce(
      async (entries: { path: string; label?: string | null }[]) => {
        order.push(`save ${entries.map((e) => e.path).join("+")}`);
        await pending;
        return {
          project_dirs: entries.map((entry) => ({
            path: entry.path,
            label: entry.label ?? null,
            exists: true,
            nested_with: null,
            is_workspace: false,
          })),
          source: "agent",
          workspace_dir: "/projects/workspace",
        };
      },
    );
    renderWithProviders(
      <SessionProjectDirectory
        scope={{ kind: "agent", agentId: "default" }}
        multiAgentDefault
        inline
        beforeChange={beforeChange}
        beginMutation={beginMutation}
      />,
    );

    await user.click(await screen.findByRole("button", { name: "extra" }));
    await user.click(
      screen.getByRole("button", { name: "projectDirectory.add" }),
    );
    await user.click(screen.getByRole("button", { name: "common.apply" }));

    await waitFor(() => {
      expect(mockSetAgentDirs).toHaveBeenCalled();
    });
    // The gate runs first: by the time the list is written the user has
    // already been asked, so a refusal can still prevent the PUT. It carries
    // the whole list — index 0 is what becomes the project directory.
    expect(order).toEqual([
      "before /projects/default+/projects/extra",
      "save /projects/default+/projects/extra",
    ]);
    expect(beginMutation).toHaveBeenCalledTimes(1);
    expect(release).not.toHaveBeenCalled();
    await act(async () => finish());
    expect(release).toHaveBeenCalledTimes(1);
  });

  it.each(["confirmation", "lease"])(
    "skips the write when %s declines",
    async (denied) => {
      const user = userEvent.setup();
      const beforeChange = vi.fn(async () => denied !== "confirmation");
      const release = vi.fn();
      const beginMutation = vi.fn(() => (denied === "lease" ? null : release));
      renderWithProviders(
        <SessionProjectDirectory
          scope={{ kind: "agent", agentId: "default" }}
          multiAgentDefault
          inline
          beforeChange={beforeChange}
          beginMutation={beginMutation}
        />,
      );

      await user.click(await screen.findByRole("button", { name: "extra" }));
      await user.click(
        screen.getByRole("button", { name: "projectDirectory.add" }),
      );
      await user.click(screen.getByRole("button", { name: "common.apply" }));

      await waitFor(() => {
        expect(beginMutation).toHaveBeenCalledTimes(1);
      });
      expect(mockSetAgentDirs).not.toHaveBeenCalled();
      expect(release).toHaveBeenCalledTimes(denied === "lease" ? 0 : 1);
      expect(beforeChange).toHaveBeenCalledTimes(denied === "lease" ? 0 : 1);
    },
  );

  it("protects inline Agent defaults until retry restores all bindings", async () => {
    const user = userEvent.setup();
    const paths = ["/projects/alpha", "/projects/beta"];
    mockGetAgentDirs
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce({
        project_dirs: paths.map((path) => ({
          path,
          label: null,
          exists: true,
          nested_with: null,
          is_workspace: false,
        })),
        source: "agent",
        workspace_dir: "/projects/workspace",
      });
    renderWithProviders(
      <SessionProjectDirectory
        scope={{ kind: "agent", agentId: "default" }}
        multiAgentDefault
        inline
      />,
    );

    const retry = await screen.findByRole("button", { name: "common.retry" });
    expect(
      screen.queryByPlaceholderText("projectDirectory.pathPlaceholder"),
    ).toBeNull();
    expect(screen.queryByRole("button", { name: "common.apply" })).toBeNull();
    expect(mockSetAgentDirs).not.toHaveBeenCalled();
    await user.click(retry);
    const list = within(await screen.findByRole("list"));
    for (const path of paths)
      expect(list.getByTitle(path)).toHaveTextContent(path);
    await user.type(
      screen.getByPlaceholderText("projectDirectory.pathPlaceholder"),
      "/projects/custom{Enter}",
    );
    await waitFor(() =>
      expect(mockSetAgentDirs).toHaveBeenCalledWith(
        ["/projects/custom", ...paths].map((path) => ({ path, label: null })),
        "default",
      ),
    );
    expect(mockSetAgentDirs).toHaveBeenCalledTimes(1);
  });

  it("renders the Agent default editor inline without another trigger", async () => {
    renderWithProviders(
      <SessionProjectDirectory
        scope={{ kind: "agent", agentId: "default" }}
        multiAgentDefault
        inline
      />,
    );

    expect(
      await screen.findByRole("button", { name: "common.apply" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", {
        name: "projectDirectory.agentTitle",
      }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText("projectDirectory.agentTitle"),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText("projectDirectory.primaryHint"),
    ).not.toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("button", { name: "projectDirectory.primaryHint" }),
    );
    expect(await screen.findByRole("tooltip")).toHaveTextContent(
      "projectDirectory.primaryHint",
    );
    expect(
      screen.queryByRole("button", {
        name: "projectDirectory.useWorkspace",
      }),
    ).not.toBeInTheDocument();
    expect(screen.getByTitle("projectDirectory.countTitle")).toHaveTextContent(
      "1",
    );
  });

  it("replaces the workspace fallback when the first Agent default is added", async () => {
    const user = userEvent.setup();
    mockGetAgentDirs.mockResolvedValueOnce({
      project_dirs: [],
      source: "workspace_fallback",
      workspace_dir: "/projects/workspace",
    });
    renderWithProviders(
      <SessionProjectDirectory
        scope={{ kind: "agent", agentId: "default" }}
        multiAgentDefault
      />,
    );

    await user.click(
      await screen.findByRole("button", {
        name: "projectDirectory.agentTitle",
      }),
    );
    await user.click(await screen.findByRole("button", { name: "extra" }));
    await user.click(
      screen.getByRole("button", { name: "projectDirectory.add" }),
    );
    await user.click(screen.getByRole("button", { name: "common.apply" }));

    await waitFor(() => {
      expect(mockSetAgentDirs).toHaveBeenCalledWith(
        [{ path: "/projects/extra", label: null }],
        "default",
      );
    });
  });

  it("keeps the picker open and reports an error when default sync fails", async () => {
    const user = userEvent.setup();
    const release = vi.fn();
    const beginMutation = vi.fn(() => release);
    mockSetAgentDirs.mockRejectedValueOnce(
      new Error("Unable to update Agent default"),
    );
    renderWithProviders(
      <SessionProjectDirectory
        scope={newSessionScope}
        beginMutation={beginMutation}
      />,
    );

    await openNewSessionPanel(user);
    await user.click(
      await screen.findByRole("checkbox", {
        name: "projectDirectory.syncAsAgentDefault",
      }),
    );
    await user.click(screen.getByRole("button", { name: "common.apply" }));

    expect(
      await screen.findByText("Unable to update Agent default"),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", {
        name: "projectDirectory.sessionTitle",
      }),
    ).toHaveAttribute("aria-expanded", "true");
    expect(getPendingProjectDirs("default", "new-session")).toBeNull();
    expect(beginMutation).toHaveBeenCalledTimes(1);
    expect(release).toHaveBeenCalledTimes(1);
  });
});

describe("SessionProjectDirectory session scope direct path input (#7588)", () => {
  const sessionScope = {
    kind: "session" as const,
    agentId: "default",
    sessionId: "sess-1",
    chatId: "chat-1",
  };
  const boundDirs = [
    {
      path: "/projects/alpha",
      label: null,
      exists: true,
      nested_with: null,
      is_workspace: false,
    },
    {
      path: "/projects/beta",
      label: null,
      exists: true,
      nested_with: null,
      is_workspace: false,
    },
  ];

  beforeEach(() => {
    vi.clearAllMocks();
    mockUseIsMobile.mockReturnValue(false);
    mockListProjects.mockResolvedValue([]);
    sessionStorage.clear();
    mockBrowseDirs.mockResolvedValue({
      current: "/projects",
      parent: "/",
      dirs: [{ name: "custom", path: "/projects/custom" }],
    });
    mockGetProjectDirs.mockResolvedValue({
      project_dirs: boundDirs,
      source: "session",
      agent_project_dir: null,
    });
    mockSetProjectDirs.mockImplementation(
      async (_chatId: string, entries: { path: string }[]) => {
        const saved = {
          project_dirs: entries.map((entry) => ({
            path: entry.path,
            label: null,
            exists: true,
            nested_with: null,
            is_workspace: false,
          })),
          source: "session",
          agent_project_dir: null,
        };
        mockGetProjectDirs.mockResolvedValue(saved);
        return saved;
      },
    );
    mockSetAgentDirs.mockImplementation(
      async (entries: { path: string; label?: string | null }[]) => ({
        project_dirs: entries.map((entry) => ({
          path: entry.path,
          label: entry.label ?? null,
          exists: true,
          nested_with: null,
          is_workspace: false,
        })),
        source: "agent",
        workspace_dir: "/projects/workspace",
      }),
    );
  });

  const openSessionPanel = async (user: ReturnType<typeof userEvent.setup>) =>
    user.click(
      await screen.findByRole("button", {
        name: "projectDirectory.sessionTitle",
      }),
    );

  const getPathInput = async () =>
    screen.findByPlaceholderText("projectDirectory.pathPlaceholder");

  it("blocks stale session saves while reopening after a failed refresh", async () => {
    const user = userEvent.setup();
    let finish!: () => void;
    mockGetProjectDirs
      .mockResolvedValueOnce({
        project_dirs: boundDirs.slice(0, 1),
        source: "session",
      })
      .mockRejectedValueOnce(new Error("offline"))
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            finish = () =>
              resolve({ project_dirs: boundDirs, source: "session" });
          }),
      );
    renderWithProviders(<SessionProjectDirectory scope={sessionScope} />);
    await screen.findByText("alpha");
    await act(async () => notifyProjectDirectoryChanged(sessionScope));
    await user.click(await screen.findByTitle("common.retry"));
    expect(mockGetProjectDirs).toHaveBeenCalledTimes(3);
    expect(
      screen.queryByPlaceholderText("projectDirectory.pathPlaceholder"),
    ).toBeNull();
    expect(screen.queryByRole("button", { name: "common.apply" })).toBeNull();
    expect(mockSetProjectDirs).not.toHaveBeenCalled();

    await act(async () => finish());
    await user.type(await getPathInput(), "/projects/custom{Enter}");
    expect(mockSetProjectDirs).toHaveBeenCalledWith(
      "chat-1",
      [
        { path: "/projects/custom", label: null },
        { path: "/projects/alpha", label: null },
        { path: "/projects/beta", label: null },
      ],
      "default",
    );
  });

  it.each(["session", "agent"])(
    "keeps local edits and external additions after a failed %s refresh",
    async (kind) => {
      const user = userEvent.setup();
      const agent = kind === "agent";
      const target = agent ? scope : sessionScope;
      const getDirs = agent ? mockGetAgentDirs : mockGetProjectDirs;
      const setDirs = agent ? mockSetAgentDirs : mockSetProjectDirs;
      const updated = [
        { ...boundDirs[0], label: "Renamed" },
        boundDirs[1],
        { ...boundDirs[0], path: "/projects/external" },
      ];
      let finish!: () => void;
      getDirs
        .mockResolvedValueOnce({ project_dirs: boundDirs, source: kind })
        .mockRejectedValueOnce(new Error("offline"))
        .mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              finish = () => resolve({ project_dirs: updated, source: kind });
            }),
        );
      renderWithProviders(
        <SessionProjectDirectory
          scope={target}
          multiAgentDefault={agent}
          inline
        />,
      );
      await user.click(
        (
          await screen.findAllByRole("button", {
            name: "projectDirectory.remove",
          })
        )[1],
      );
      await user.type(await getPathInput(), "/projects/custom");
      await act(async () =>
        notifyProjectDirectoryChanged(target, { preserveTabs: true }),
      );
      await user.click(
        await screen.findByRole("button", { name: "common.retry" }),
      );
      expect(screen.queryByRole("button", { name: "common.apply" })).toBeNull();
      expect(setDirs).not.toHaveBeenCalled();
      await act(async () => finish());
      expect(await getPathInput()).toHaveValue("/projects/custom");
      await user.click(screen.getByRole("button", { name: "common.apply" }));
      const expected = [
        { path: "/projects/alpha", label: "Renamed" },
        { path: "/projects/external", label: null },
        { path: "/projects/custom", label: null },
      ];
      expect(setDirs).toHaveBeenCalledWith(
        ...(agent ? [expected] : ["chat-1", expected]),
        "default",
      );
    },
  );

  it.each([
    { edit: "none", remote: "BA", expected: "BA" },
    { edit: "append", remove: "C", remote: "BA", expected: "BA" },
    { edit: "append", remote: "BA", expected: "BAC" },
    { edit: "append", remote: "BCA", expected: "BCA" },
    { edit: "promote", remote: "ABD", expected: "BAD" },
    { edit: "promote", remote: "DA", expected: "DA" },
    { edit: "none", remove: "A", remote: "DAB", expected: "DB" },
    { edit: "promote", remove: "B", remote: "DAB", expected: "DA" },
  ])(
    "merges server order on retry ($edit, remove $remove, $remote -> $expected)",
    async ({ edit, remove, remote, expected }) => {
      const user = userEvent.setup();
      const paths: Record<string, string> = {
        A: "/projects/alpha",
        B: "/projects/beta",
        C: "/projects/custom",
        D: "/projects/external",
      };
      renderWithProviders(
        <SessionProjectDirectory scope={sessionScope} inline />,
      );
      const input = await getPathInput();
      if (edit === "append") {
        await user.type(input, paths.C);
        await user.click(
          screen.getByRole("button", { name: "projectDirectory.add" }),
        );
      }
      if (edit === "promote") {
        await user.click(
          screen.getByRole("button", { name: "projectDirectory.makePrimary" }),
        );
      }
      if (remove) {
        const row = screen.getByTitle(paths[remove]).closest("li")!;
        await user.click(
          within(row).getByRole("button", { name: "projectDirectory.remove" }),
        );
      }
      mockGetProjectDirs
        .mockRejectedValueOnce(new Error("offline"))
        .mockResolvedValueOnce({
          project_dirs: [...remote].map((key) => ({
            ...boundDirs[0],
            path: paths[key],
          })),
          source: "session",
        });
      await act(async () =>
        notifyProjectDirectoryChanged(sessionScope, { preserveTabs: true }),
      );
      await user.click(
        await screen.findByRole("button", { name: "common.retry" }),
      );
      const rows = await screen.findAllByRole("listitem");
      expect(rows).toHaveLength(expected.length);
      rows.forEach((row, i) =>
        expect(within(row).getByTitle(paths[expected[i]])).toBeInTheDocument(),
      );
      await user.click(screen.getByRole("button", { name: "common.apply" }));
      if (expected === remote) {
        expect(mockSetProjectDirs).not.toHaveBeenCalled();
      } else {
        expect(mockSetProjectDirs).toHaveBeenCalledWith(
          "chat-1",
          [...expected].map((key) => ({ path: paths[key], label: null })),
          "default",
        );
      }
    },
  );

  it("cancels a save if the directory list changes during confirmation", async () => {
    const user = userEvent.setup();
    let confirm!: () => void;
    const beforeChange = () =>
      new Promise<boolean>((resolve) => {
        confirm = () => resolve(true);
      });
    renderWithProviders(
      <SessionProjectDirectory
        scope={sessionScope}
        beforeChange={beforeChange}
        inline
      />,
    );
    await user.type(await getPathInput(), "/projects/custom{Enter}");
    mockGetProjectDirs.mockResolvedValueOnce({
      project_dirs: boundDirs.slice(0, 1),
      source: "session",
    });
    await act(async () => notifyProjectDirectoryChanged(sessionScope));
    await act(async () => confirm());
    expect(mockSetProjectDirs).not.toHaveBeenCalled();
    expect(await getPathInput()).toHaveValue("/projects/custom");
  });

  it("keeps all merged paths visible until the user resolves an overflow", async () => {
    const user = userEvent.setup();
    renderWithProviders(
      <SessionProjectDirectory scope={sessionScope} inline />,
    );
    await user.type(await getPathInput(), "/projects/custom");
    await user.click(
      screen.getByRole("button", { name: "projectDirectory.add" }),
    );
    const external = Array.from({ length: 8 }, (_, index) => ({
      ...boundDirs[0],
      path: `/projects/external-${index}`,
    }));
    mockGetProjectDirs.mockResolvedValueOnce({
      project_dirs: [...boundDirs, ...external],
      source: "session",
    });
    await act(async () =>
      notifyProjectDirectoryChanged(sessionScope, { preserveTabs: true }),
    );
    expect(screen.getAllByRole("listitem")).toHaveLength(11);
    const apply = screen.getByRole("button", { name: "common.apply" });
    expect(apply).toBeDisabled();
    await user.type(await getPathInput(), "/projects/beta{Enter}");
    expect(mockSetProjectDirs).not.toHaveBeenCalled();
    await user.click(
      screen.getAllByRole("button", { name: "projectDirectory.remove" })[1],
    );
    expect(apply).toBeEnabled();
  });

  it("blocks edits until a failed session read succeeds in the open panel", async () => {
    mockGetProjectDirs
      .mockRejectedValueOnce(new Error("offline"))
      .mockRejectedValueOnce(new Error("still offline"));
    const user = userEvent.setup();
    renderWithProviders(<SessionProjectDirectory scope={sessionScope} />);

    await user.click(await screen.findByTitle("common.retry"));
    const retry = await screen.findByRole("button", { name: "common.retry" });
    expect(
      screen.queryByPlaceholderText("projectDirectory.pathPlaceholder"),
    ).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "common.apply" })).toBeNull();
    await user.click(retry);
    expect(await screen.findByTitle("/projects/beta")).toHaveTextContent(
      "/projects/beta",
    );
    expect(mockSetProjectDirs).not.toHaveBeenCalled();
  });

  it("restores bound session directories on retry and keeps them on save", async () => {
    mockGetProjectDirs.mockRejectedValueOnce(new Error("offline"));
    const user = userEvent.setup();
    renderWithProviders(<SessionProjectDirectory scope={sessionScope} />);

    await user.click(await screen.findByTitle("common.retry"));
    const list = within(await screen.findByRole("list"));
    expect(list.getAllByRole("listitem")).toHaveLength(2);
    for (const { path } of boundDirs) {
      expect(list.getByTitle(path)).toHaveTextContent(path);
    }

    await user.type(await getPathInput(), "/projects/custom{Enter}");
    await waitFor(() =>
      expect(mockSetProjectDirs).toHaveBeenCalledWith(
        "chat-1",
        [
          { path: "/projects/custom", label: null },
          { path: "/projects/alpha", label: null },
          { path: "/projects/beta", label: null },
        ],
        "default",
      ),
    );
  });

  it.each(["remove", "make primary", "add"])(
    "keeps an unsaved %s when the first message confirms directories",
    async (edit) => {
      setPendingProjectDirectory("default", "sess-1", boundDirs);
      const user = userEvent.setup();
      renderWithProviders(<SessionProjectDirectory scope={sessionScope} />);
      await openSessionPanel(user);

      let paths: string[];
      if (edit === "remove") {
        await user.click(
          screen.getAllByRole("button", { name: "projectDirectory.remove" })[1],
        );
        paths = ["/projects/alpha"];
      } else if (edit === "make primary") {
        await user.click(
          screen.getByRole("button", { name: "projectDirectory.makePrimary" }),
        );
        paths = ["/projects/beta", "/projects/alpha"];
      } else {
        await user.type(await getPathInput(), "/projects/custom");
        await user.click(
          screen.getByRole("button", { name: "projectDirectory.add" }),
        );
        paths = ["/projects/alpha", "/projects/beta", "/projects/custom"];
      }

      await act(async () => {
        setPendingProjectDirectory("default", "sess-1", null);
        notifyProjectDirectoryChanged(sessionScope, { preserveTabs: true });
      });
      await user.click(screen.getByRole("button", { name: "common.apply" }));

      await waitFor(() => {
        expect(mockSetProjectDirs).toHaveBeenCalledWith(
          "chat-1",
          paths.map((path) => ({ path, label: null })),
          "default",
        );
      });
    },
  );

  it("keeps edits made while directory confirmation is loading", async () => {
    setPendingProjectDirectory("default", "sess-1", boundDirs);
    let confirm!: (value: unknown) => void;
    mockGetProjectDirs.mockReturnValueOnce(
      new Promise((resolve) => {
        confirm = resolve;
      }),
    );
    const user = userEvent.setup();
    renderWithProviders(<SessionProjectDirectory scope={sessionScope} />);
    await openSessionPanel(user);

    act(() => {
      setPendingProjectDirectory("default", "sess-1", null);
      notifyProjectDirectoryChanged(sessionScope, { preserveTabs: true });
    });
    await user.click(
      screen.getAllByRole("button", { name: "projectDirectory.remove" })[1],
    );
    await act(async () => {
      confirm({
        project_dirs: boundDirs,
        source: "session",
        agent_project_dir: null,
      });
    });
    await user.click(screen.getByRole("button", { name: "common.apply" }));

    await waitFor(() => {
      expect(mockSetProjectDirs).toHaveBeenCalledWith(
        "chat-1",
        [{ path: "/projects/alpha", label: null }],
        "default",
      );
    });
  });

  it("refreshes an unedited open panel with confirmed directory details", async () => {
    setPendingProjectDirectory("default", "sess-1", boundDirs);
    mockGetProjectDirs.mockResolvedValue({
      project_dirs: [{ ...boundDirs[0], label: "Confirmed project" }],
      source: "session",
      agent_project_dir: null,
    });
    const user = userEvent.setup();
    renderWithProviders(<SessionProjectDirectory scope={sessionScope} />);
    await openSessionPanel(user);

    await act(async () => {
      setPendingProjectDirectory("default", "sess-1", null);
      notifyProjectDirectoryChanged(sessionScope, { preserveTabs: true });
    });

    expect(await screen.findByText("Confirmed project")).toBeInTheDocument();
    expect(
      screen.getAllByRole("button", { name: "projectDirectory.remove" }),
    ).toHaveLength(1);
  });

  it("replaces a pending selection when another directory is saved", async () => {
    setPendingProjectDirectory("default", "sess-1", [
      { path: "/projects/custom", label: null },
    ]);
    const user = userEvent.setup();
    renderWithProviders(<SessionProjectDirectory scope={sessionScope} />);

    await openSessionPanel(user);
    await user.type(await getPathInput(), "/projects/next{Enter}");

    await waitFor(() => {
      expect(getPendingProjectDirs("default", "sess-1")).toBeNull();
      expect(
        screen.getByRole("button", { name: "projectDirectory.sessionTitle" }),
      ).toHaveTextContent("next");
    });
  });

  it("clears a pending selection when the default is restored", async () => {
    setPendingProjectDirectory("default", "sess-1", [
      { path: "/projects/custom", label: null },
    ]);
    mockClearProjectDirs.mockResolvedValue({});
    mockGetProjectDirs.mockResolvedValue({
      project_dirs: [],
      source: "workspace_fallback",
      agent_project_dir: null,
    });
    mockGetChatDirectory.mockResolvedValue({
      project_dir: "/projects/workspace",
      source: "workspace_fallback",
      agent_project_dir: null,
      exists: true,
    });
    const user = userEvent.setup();
    const release = vi.fn();
    const beginMutation = vi.fn(() => release);
    renderWithProviders(
      <SessionProjectDirectory
        scope={sessionScope}
        beginMutation={beginMutation}
      />,
    );
    await openSessionPanel(user);

    await user.click(
      screen.getByRole("button", { name: "projectDirectory.restoreDefault" }),
    );

    await waitFor(() => {
      expect(getPendingProjectDirs("default", "sess-1")).toBeNull();
      expect(
        screen.getByRole("button", { name: "projectDirectory.sessionTitle" }),
      ).toHaveTextContent("workspace");
    });
    expect(beginMutation).toHaveBeenCalledTimes(1);
    expect(release).toHaveBeenCalledTimes(1);
  });

  it("always shows the long-term default option on session scope", async () => {
    const user = userEvent.setup();
    renderWithProviders(<SessionProjectDirectory scope={sessionScope} />);

    await openSessionPanel(user);

    expect(await getPathInput()).toBeInTheDocument();
    expect(
      screen.getByRole("checkbox", {
        name: "projectDirectory.syncAsAgentDefault",
      }),
    ).not.toBeChecked();
  });

  it("updates both the current task and Agent defaults when checked", async () => {
    const user = userEvent.setup();
    renderWithProviders(
      <SessionProjectDirectory scope={sessionScope} inline />,
    );

    const syncDefault = await screen.findByRole("checkbox", {
      name: "projectDirectory.syncAsAgentDefault",
    });
    await user.click(syncDefault);
    expect(syncDefault).toBeChecked();
    await user.click(screen.getByRole("button", { name: "common.apply" }));

    const payload = [
      { path: "/projects/alpha", label: null },
      { path: "/projects/beta", label: null },
    ];
    await waitFor(() => {
      expect(mockSetAgentDirs).toHaveBeenCalledWith(payload, "default");
      expect(mockSetProjectDirs).toHaveBeenCalledWith(
        "chat-1",
        payload,
        "default",
      );
    });
  });

  it("pastes a POSIX path + Enter switches the primary, keeping other dirs", async () => {
    const user = userEvent.setup();
    renderWithProviders(<SessionProjectDirectory scope={sessionScope} />);

    await openSessionPanel(user);
    await user.type(await getPathInput(), "/home/user/deep/project{Enter}");

    await waitFor(() => {
      expect(mockSetProjectDirs).toHaveBeenCalledWith(
        "chat-1",
        [
          { path: "/home/user/deep/project", label: null },
          { path: "/projects/alpha", label: null },
          { path: "/projects/beta", label: null },
        ],
        "default",
      );
    });
    // The always-live trigger already advertises the new primary.
    expect(
      screen.getByRole("button", { name: "projectDirectory.sessionTitle" }),
    ).toHaveTextContent("project");
    // A successful switch closes the panel (its overlay keeps a frozen copy
    // while closed), so reopen it to read the live state: the committed
    // primary is listed first and the input is cleared.
    await openSessionPanel(user);
    expect(
      screen.getAllByText("/home/user/deep/project").length,
    ).toBeGreaterThanOrEqual(1);
    expect(await getPathInput()).toHaveValue("");
  });

  it("trims surrounding whitespace before switching", async () => {
    const user = userEvent.setup();
    renderWithProviders(<SessionProjectDirectory scope={sessionScope} />);

    await openSessionPanel(user);
    await user.type(await getPathInput(), "  /projects/typed  {Enter}");

    await waitFor(() => {
      expect(mockSetProjectDirs).toHaveBeenCalledWith(
        "chat-1",
        [
          { path: "/projects/typed", label: null },
          { path: "/projects/alpha", label: null },
          { path: "/projects/beta", label: null },
        ],
        "default",
      );
    });
  });

  it("passes Windows absolute paths through without canonicalization", async () => {
    const user = userEvent.setup();
    renderWithProviders(<SessionProjectDirectory scope={sessionScope} />);

    await openSessionPanel(user);
    await user.type(
      await getPathInput(),
      "C:\\Users\\test\\deep\\project{Enter}",
    );

    await waitFor(() => {
      expect(mockSetProjectDirs).toHaveBeenCalledWith(
        "chat-1",
        [
          { path: "C:\\Users\\test\\deep\\project", label: null },
          { path: "/projects/alpha", label: null },
          { path: "/projects/beta", label: null },
        ],
        "default",
      );
    });
  });

  it("fills the direct input when a browsed directory is picked", async () => {
    const user = userEvent.setup();
    renderWithProviders(<SessionProjectDirectory scope={sessionScope} />);

    await openSessionPanel(user);
    await user.click(await screen.findByRole("button", { name: /custom/ }));

    expect(await getPathInput()).toHaveValue("/projects/custom");
    expect(mockSetProjectDirs).not.toHaveBeenCalled();
  });

  it("applies a browsed directory without requiring Add", async () => {
    const user = userEvent.setup();
    renderWithProviders(<SessionProjectDirectory scope={sessionScope} />);

    await openSessionPanel(user);
    await user.click(await screen.findByRole("button", { name: /custom/ }));
    const apply = screen.getByRole("button", { name: "common.apply" });

    expect(apply).toBeEnabled();
    await user.click(apply);

    await waitFor(() => {
      expect(mockSetProjectDirs).toHaveBeenCalledWith(
        "chat-1",
        [
          { path: "/projects/alpha", label: null },
          { path: "/projects/beta", label: null },
          { path: "/projects/custom", label: null },
        ],
        "default",
      );
    });
  });

  it("applies a workspace project without requiring Add", async () => {
    const user = userEvent.setup();
    mockListProjects.mockResolvedValueOnce([
      {
        path: "/projects/catalog",
        name: "catalog",
        is_git: true,
        is_active: false,
      },
    ]);
    renderWithProviders(<SessionProjectDirectory scope={sessionScope} />);

    await openSessionPanel(user);
    await user.click(await screen.findByRole("button", { name: /catalog/ }));
    await user.click(screen.getByRole("button", { name: "common.apply" }));

    await waitFor(() => {
      expect(mockSetProjectDirs).toHaveBeenCalledWith(
        "chat-1",
        [
          { path: "/projects/alpha", label: null },
          { path: "/projects/beta", label: null },
          { path: "/projects/catalog", label: null },
        ],
        "default",
      );
    });
  });

  it("makes the first directly applied directory primary", async () => {
    const user = userEvent.setup();
    mockGetProjectDirs.mockResolvedValueOnce({
      project_dirs: [],
      source: "workspace_fallback",
      agent_project_dir: null,
    });
    mockGetChatDirectory.mockResolvedValueOnce({
      project_dir: "/projects/workspace",
      source: "workspace_fallback",
      agent_project_dir: null,
      exists: true,
    });
    renderWithProviders(<SessionProjectDirectory scope={sessionScope} />);

    await openSessionPanel(user);
    await user.click(await screen.findByRole("button", { name: /custom/ }));
    await user.click(screen.getByRole("button", { name: "common.apply" }));

    await waitFor(() => {
      expect(mockSetProjectDirs).toHaveBeenCalledWith(
        "chat-1",
        [
          { path: "/projects/custom", label: null },
          { path: "/projects/workspace", label: null },
        ],
        "default",
      );
    });
  });

  it("makes an already-bound typed path the primary", async () => {
    const user = userEvent.setup();
    renderWithProviders(<SessionProjectDirectory scope={sessionScope} />);

    await openSessionPanel(user);
    await user.type(await getPathInput(), "/projects/beta{Enter}");

    await waitFor(() => {
      expect(mockSetProjectDirs).toHaveBeenCalledWith(
        "chat-1",
        [
          { path: "/projects/beta", label: null },
          { path: "/projects/alpha", label: null },
        ],
        "default",
      );
    });
  });

  it("shows a backend error without polluting the bound list", async () => {
    const user = userEvent.setup();
    mockSetProjectDirs.mockRejectedValueOnce(
      new Error("Not a directory: /nope"),
    );
    renderWithProviders(<SessionProjectDirectory scope={sessionScope} />);

    await openSessionPanel(user);
    await user.type(await getPathInput(), "/nope{Enter}");

    await waitFor(() => {
      expect(mockSetProjectDirs).toHaveBeenCalledTimes(1);
    });
    expect(
      await screen.findByText("Not a directory: /nope"),
    ).toBeInTheDocument();
    // Previously bound directories are still rendered. Ant Design may retain
    // a frozen overlay copy while the live panel updates, so do not require
    // these path labels to be unique in the document.
    expect(screen.getAllByText("/projects/alpha").length).toBeGreaterThan(0);
    expect(screen.getAllByText("/projects/beta").length).toBeGreaterThan(0);
  });

  it("does nothing destructive on Enter with the current primary", async () => {
    const user = userEvent.setup();
    renderWithProviders(<SessionProjectDirectory scope={sessionScope} />);

    await openSessionPanel(user);
    await user.type(await getPathInput(), "/projects/alpha{Enter}");

    // No request: the primary is already bound first.
    expect(mockSetProjectDirs).not.toHaveBeenCalled();
    // The queue is dismissed without dropping any binding.
    expect(await getPathInput()).toHaveValue("");
  });

  it("does not switch on blur", async () => {
    const user = userEvent.setup();
    renderWithProviders(<SessionProjectDirectory scope={sessionScope} />);

    await openSessionPanel(user);
    await user.type(await getPathInput(), "/projects/typed");
    await user.tab();

    expect(mockSetProjectDirs).not.toHaveBeenCalled();
  });

  it("does not switch on Enter with an empty input", async () => {
    const user = userEvent.setup();
    renderWithProviders(<SessionProjectDirectory scope={sessionScope} />);

    await openSessionPanel(user);
    const input = await getPathInput();
    input.focus();
    await user.keyboard("{Enter}");

    expect(mockSetProjectDirs).not.toHaveBeenCalled();
  });
});
