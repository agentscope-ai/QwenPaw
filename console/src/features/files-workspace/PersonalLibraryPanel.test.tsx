import {
  act,
  render as renderReact,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { ConfigProvider, message } from "antd";
import type { ReactElement } from "react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import i18n from "../../i18n";
import PersonalLibraryPanel from "./PersonalLibraryPanel";
import { clearAccessSession } from "../../api/authSession";

const render = (ui: ReactElement) =>
  renderReact(ui, {
    wrapper: ({ children }) => (
      <ConfigProvider theme={{ token: { motion: false } }}>
        {children}
      </ConfigProvider>
    ),
  });

const mocks = vi.hoisted(() => ({
  list: vi.fn(),
  listPage: vi.fn(),
  upload: vi.fn(),
  move: vi.fn(),
  remove: vi.fn(),
  indexStatus: vi.fn(),
  rebuildIndex: vi.fn(),
  versions: vi.fn(),
  downloadUrl: vi.fn(
    (id: string) => `/api/console/personal-library/documents/${id}/download`,
  ),
}));
const downloadFile = vi.hoisted(() => vi.fn().mockResolvedValue(undefined));
vi.mock("../../utils/downloadFileFromUrl", () => ({
  downloadFileFromUrl: downloadFile,
  DownloadCancelledError: class extends Error {},
}));

vi.mock("../../api/modules/personalLibrary", () => ({
  personalLibraryApi: mocks,
}));

const document = {
  id: "doc-a",
  name: "合同.md",
  relative_path: "采购/合同.md",
  size: 20,
  media_type: "text/markdown",
  sha256: "a",
  created_at: "2026-11-07T00:00:00Z",
  updated_at: "2026-11-07T00:00:00Z",
};

async function chooseAction(
  user: ReturnType<typeof userEvent.setup>,
  label: string,
) {
  await user.click(
    await screen.findByRole("button", { name: `${label}：合同.md` }),
  );
}

describe("PersonalLibraryPanel", () => {
  beforeEach(async () => {
    await i18n.changeLanguage("zh");
    mocks.listPage.mockReset();
    mocks.upload.mockReset();
    downloadFile.mockReset().mockResolvedValue(undefined);
    mocks.listPage.mockResolvedValue({ items: [], total: 0 });
    mocks.move.mockReset();
    mocks.remove.mockReset();
    mocks.list.mockReset().mockResolvedValue([]);
    mocks.indexStatus.mockReset().mockResolvedValue([]);
    mocks.rebuildIndex.mockReset().mockResolvedValue([]);
    mocks.versions.mockReset().mockResolvedValue([]);
    mocks.upload.mockResolvedValue({
      id: "doc-upload",
      relative_path: "guide.pdf",
      name: "guide.pdf",
      media_type: "application/pdf",
      size: 1,
      sha256: "b".repeat(64),
      created_at: "2026-09-04T00:00:00Z",
      updated_at: "2026-09-04T00:00:00Z",
    });
  });

  it("only exposes upload instead of Markdown creation", async () => {
    render(<PersonalLibraryPanel requestContext={{ agentId: "agent-a" }} />);

    expect(
      await screen.findByRole("button", { name: "上传文件" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "新建 Markdown" }),
    ).not.toBeInTheDocument();
  });

  it("exposes named row actions directly and only offers sharing when available", async () => {
    const user = userEvent.setup();
    const onShare = vi.fn();
    mocks.listPage.mockResolvedValue({ items: [document], total: 1 });
    const { rerender } = render(<PersonalLibraryPanel onShare={onShare} />);
    for (const action of ["详情", "分享", "下载原件", "重命名", "删除"]) {
      expect(
        await screen.findByRole("button", { name: `${action}：合同.md` }),
      ).toBeVisible();
    }
    expect(
      screen.queryByRole("button", { name: "合同.md 的操作菜单" }),
    ).not.toBeInTheDocument();
    await chooseAction(user, "分享");
    expect(onShare).toHaveBeenCalledWith(document);
    rerender(<PersonalLibraryPanel />);
    expect(
      screen.queryByRole("button", { name: "分享：合同.md" }),
    ).not.toBeInTheDocument();
  });

  it("prevents repeated downloads and file changes until the download finishes", async () => {
    const user = userEvent.setup();
    let finish!: () => void;
    downloadFile.mockImplementation(
      () =>
        new Promise<void>((resolve) => {
          finish = resolve;
        }),
    );
    mocks.listPage.mockResolvedValue({ items: [document], total: 1 });
    render(<PersonalLibraryPanel />);
    const downloadButton = await screen.findByRole("button", {
      name: "下载原件：合同.md",
    });
    await user.dblClick(downloadButton);
    expect(downloadFile).toHaveBeenCalledTimes(1);
    expect(downloadButton).toBeDisabled();
    expect(
      screen.getByRole("button", { name: "重命名：合同.md" }),
    ).toBeDisabled();
    expect(
      screen.getByRole("button", { name: "删除：合同.md" }),
    ).toBeDisabled();
    await act(async () => finish());
    expect(downloadButton).toBeEnabled();
    expect(screen.getByRole("button", { name: "删除：合同.md" })).toBeEnabled();
  });

  it("opens the immutable version from details without displaying a private storage path", async () => {
    const user = userEvent.setup();
    const onOpen = vi.fn();
    mocks.listPage.mockResolvedValue({
      items: [
        {
          ...document,
          relative_path: "doc-a/artifacts/合同.md",
          source_kind: "generated",
          source_agent_key: "private-agent-key",
        },
      ],
      total: 1,
    });
    mocks.versions.mockResolvedValue([
      {
        id: "fixed-version",
        document_id: document.id,
        name: document.name,
        media_type: document.media_type,
        size: document.size,
        created_at: document.created_at,
        current: true,
      },
    ]);
    render(<PersonalLibraryPanel onOpen={onOpen} />);
    await chooseAction(user, "详情");
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText("v1")).toBeInTheDocument();
    expect(
      screen.queryByText("doc-a/artifacts/合同.md"),
    ).not.toBeInTheDocument();
    expect(screen.queryByText("private-agent-key")).not.toBeInTheDocument();
    await user.click(
      within(dialog).getByRole("button", { name: "预览此版本" }),
    );
    expect(onOpen).toHaveBeenCalledWith(
      expect.objectContaining({
        stableId: "fixed-version",
        category: "library",
      }),
    );
  });

  it("uploads a local file into the personal library through the batch queue", async () => {
    const user = userEvent.setup();
    render(<PersonalLibraryPanel requestContext={{ agentId: "agent-a" }} />);
    const file = new File(["guide"], "guide.pdf", { type: "application/pdf" });
    await user.click(await screen.findByRole("button", { name: "上传文件" }));
    await user.upload(screen.getByLabelText("选择多个知识文件"), file);
    await user.click(screen.getByRole("button", { name: "开始上传（1）" }));
    expect(mocks.upload).toHaveBeenCalledWith(
      file,
      { agentId: "agent-a" },
      undefined,
    );
  });

  it("shows an item upload failure and permits a retry", async () => {
    const user = userEvent.setup();
    mocks.upload.mockRejectedValueOnce(new Error("upload rejected"));
    render(<PersonalLibraryPanel requestContext={{ agentId: "agent-a" }} />);
    await user.click(await screen.findByRole("button", { name: "上传文件" }));
    await user.upload(
      screen.getByLabelText("选择多个知识文件"),
      new File(["x"], "guide.txt"),
    );
    await user.click(screen.getByRole("button", { name: "开始上传（1）" }));
    await waitFor(() =>
      expect(
        screen.getByText("上传失败，请检查网络或文件后重试。"),
      ).toBeVisible(),
    );
    expect(
      screen.getByRole("button", { name: "重试失败项（1）" }),
    ).toBeEnabled();
  });

  it("explains a same-name upload conflict in user-facing language", async () => {
    const user = userEvent.setup();
    mocks.upload.mockRejectedValueOnce(new Error("library_document_exists"));
    render(<PersonalLibraryPanel requestContext={{ agentId: "agent-a" }} />);
    await user.click(await screen.findByRole("button", { name: "上传文件" }));
    await user.upload(
      screen.getByLabelText("选择多个知识文件"),
      new File(["x"], "guide.txt"),
    );
    await user.click(screen.getByRole("button", { name: "开始上传（1）" }));
    await waitFor(() =>
      expect(
        screen.getByText(
          "同名文件已存在，请改名后上传，或从原资料上传新版本。",
        ),
      ).toBeVisible(),
    );
  });

  it("keeps the upload queue and failed items available after a partial-success list refresh", async () => {
    const user = userEvent.setup();
    const first = new File(["one"], "one.txt");
    const second = new File(["two"], "two.txt");
    mocks.listPage
      .mockResolvedValueOnce({ items: [], total: 0 })
      .mockResolvedValue({ items: [document], total: 1 });
    mocks.upload
      .mockResolvedValueOnce(document)
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce(document);
    render(<PersonalLibraryPanel />);
    await user.click(await screen.findByRole("button", { name: "上传文件" }));
    await user.upload(screen.getByLabelText("选择多个知识文件"), [
      first,
      second,
    ]);
    await user.click(screen.getByRole("button", { name: "开始上传（2）" }));
    await waitFor(() => expect(mocks.listPage).toHaveBeenCalledTimes(2));
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(screen.getByText("one.txt")).toBeInTheDocument();
    expect(screen.getByText("two.txt")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "重试失败项（1）" }));
    await waitFor(() => expect(mocks.listPage).toHaveBeenCalledTimes(3));
    expect(mocks.upload.mock.calls.map(([file]) => file.name)).toEqual([
      "one.txt",
      "two.txt",
      "two.txt",
    ]);
  });

  it("does not show the previous agent's late list response", async () => {
    let resolveAgentA!: (value: unknown) => void;
    mocks.listPage
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveAgentA = resolve;
          }),
      )
      .mockResolvedValueOnce({
        items: [
          { id: "doc-b", name: "agent-b.md", relative_path: "agent-b.md" },
        ],
        total: 1,
      });
    const { rerender } = render(
      <PersonalLibraryPanel requestContext={{ agentId: "agent-a" }} />,
    );

    rerender(<PersonalLibraryPanel requestContext={{ agentId: "agent-b" }} />);
    expect((await screen.findAllByText("agent-b.md"))[0]).toBeVisible();
    await act(async () =>
      resolveAgentA({
        items: [
          { id: "doc-a", name: "agent-a.md", relative_path: "agent-a.md" },
        ],
        total: 1,
      }),
    );

    await vi.waitFor(() =>
      expect(screen.queryByText("agent-a.md")).not.toBeInTheDocument(),
    );
    expect(mocks.listPage).toHaveBeenNthCalledWith(
      1,
      "",
      0,
      20,
      { agentId: "agent-a" },
      expect.any(AbortSignal),
      undefined,
    );
    expect(mocks.listPage).toHaveBeenNthCalledWith(
      2,
      "",
      0,
      20,
      { agentId: "agent-b" },
      expect.any(AbortSignal),
      undefined,
    );
  });

  it("renames within the same directory with the selected document revision", async () => {
    const user = userEvent.setup();
    const onChanged = vi.fn();
    mocks.listPage.mockResolvedValue({ items: [document], total: 1 });
    mocks.move.mockResolvedValue({
      ...document,
      name: "正式合同.md",
      relative_path: "采购/正式合同.md",
    });
    render(
      <PersonalLibraryPanel
        requestContext={{ agentId: "agent-a" }}
        onDocumentChanged={onChanged}
      />,
    );
    await chooseAction(user, "重命名");
    const dialog = within(screen.getByRole("dialog"));
    await user.clear(dialog.getByLabelText("保存路径"));
    await user.type(dialog.getByLabelText("保存路径"), "正式合同.md");
    await user.click(dialog.getByRole("button", { name: "确 认" }));
    expect(mocks.move).toHaveBeenCalledWith(document, "采购/正式合同.md", {
      agentId: "agent-a",
    });
    expect(onChanged).toHaveBeenCalledWith(
      "doc-a",
      expect.objectContaining({ relative_path: "采购/正式合同.md" }),
    );
  });

  it("keeps a failed rename dialog open with a useful conflict message", async () => {
    const user = userEvent.setup();
    mocks.listPage.mockResolvedValue({ items: [document], total: 1 });
    mocks.move.mockRejectedValue(new Error("library_document_changed"));
    render(<PersonalLibraryPanel requestContext={{ agentId: "agent-a" }} />);
    await chooseAction(user, "重命名");
    await user.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "确 认" }),
    );
    expect(
      within(screen.getByRole("dialog")).getByRole("alert"),
    ).toHaveTextContent("文件已被修改，请取消操作并刷新列表后重试。");
  });

  it("requires confirmation to delete and returns from a now-empty last page", async () => {
    const user = userEvent.setup();
    const changed = vi.fn();
    mocks.listPage
      .mockResolvedValueOnce({ items: [document], total: 21 })
      .mockResolvedValueOnce({ items: [document], total: 21 })
      .mockResolvedValueOnce({ items: [], total: 20 })
      .mockResolvedValue({
        items: [{ ...document, id: "remaining", name: "剩余.md" }],
        total: 20,
      });
    mocks.remove.mockResolvedValue(undefined);
    render(
      <PersonalLibraryPanel
        requestContext={{ agentId: "agent-a" }}
        onDocumentChanged={changed}
      />,
    );
    await user.click(await screen.findByTitle("2"));
    await chooseAction(user, "删除");
    expect(mocks.remove).not.toHaveBeenCalled();
    await user.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "确 认" }),
    );
    expect(changed).toHaveBeenCalledWith(document.id, null);
    expect(
      await screen.findByRole("button", { name: "剩余.md" }),
    ).toBeVisible();
    expect(mocks.listPage).toHaveBeenLastCalledWith(
      "",
      0,
      20,
      { agentId: "agent-a" },
      expect.any(AbortSignal),
      undefined,
    );
  });

  it.each([
    {
      cleanupPending: false,
      feedback: "文件已删除，未被其他知识使用的内容已清理",
    },
    {
      cleanupPending: true,
      feedback: "文件已删除，磁盘清理暂未完成，系统会自动重试",
    },
  ])(
    "refreshes deleted files and reports cleanup_pending=$cleanupPending",
    async ({ cleanupPending, feedback }) => {
      const user = userEvent.setup();
      const changed = vi.fn();
      mocks.listPage
        .mockResolvedValueOnce({ items: [document], total: 1 })
        .mockResolvedValue({ items: [], total: 0 });
      mocks.remove.mockResolvedValue({
        deleted: true,
        cleanup_pending: cleanupPending,
      });
      render(<PersonalLibraryPanel onDocumentChanged={changed} />);
      await chooseAction(user, "删除");
      const dialog = within(screen.getByRole("dialog"));
      expect(dialog.getByRole("alert")).toHaveTextContent(
        "永久删除知识库中此文件及历史版本，并使分享和知识引用失效。企业库副本、原对话附件及其他有效知识共用的内容不受影响。",
      );
      expect(mocks.remove).not.toHaveBeenCalled();
      await user.click(dialog.getByRole("button", { name: "确 认" }));
      expect(await screen.findByText(feedback)).toBeVisible();
      expect(changed).toHaveBeenCalledWith(document.id, null);
      await waitFor(() =>
        expect(screen.queryByRole("dialog")).not.toBeInTheDocument(),
      );
      expect(
        screen.queryByRole("button", { name: "合同.md" }),
      ).not.toBeInTheDocument();
      expect(mocks.listPage).toHaveBeenCalledTimes(2);
      message.destroy();
    },
  );

  it("searches on the server and resets pagination", async () => {
    const user = userEvent.setup();
    mocks.listPage.mockResolvedValue({ items: [document], total: 21 });
    render(<PersonalLibraryPanel requestContext={{ agentId: "agent-a" }} />);
    await user.click(await screen.findByTitle("2"));
    await user.type(screen.getByLabelText("搜索文件名或路径"), "合同{Enter}");
    expect(mocks.listPage).toHaveBeenLastCalledWith(
      "合同",
      0,
      20,
      { agentId: "agent-a" },
      expect.any(AbortSignal),
      undefined,
    );
  });

  it("filters sources on the server before pagination and downloads the original by ID", async () => {
    const user = userEvent.setup();
    mocks.listPage
      .mockResolvedValueOnce({
        items: [{ ...document, source_kind: "uploaded" }],
        total: 23,
      })
      .mockResolvedValueOnce({
        items: [{ ...document, source_kind: "uploaded" }],
        total: 23,
      })
      .mockResolvedValueOnce({
        items: [{ ...document, source_kind: "generated" }],
        total: 1,
      });
    render(<PersonalLibraryPanel />);

    expect(await screen.findByText("我上传的")).toBeInTheDocument();
    await user.click(await screen.findByTitle("2"));
    await user.click(screen.getByRole("combobox", { name: "资料来源" }));
    await user.click(await screen.findByText("智能体生成的"));
    expect(mocks.listPage).toHaveBeenLastCalledWith(
      "",
      0,
      20,
      undefined,
      expect.any(AbortSignal),
      "generated",
    );

    await chooseAction(user, "下载原件");
    expect(downloadFile).toHaveBeenCalledWith(
      "/api/console/personal-library/documents/doc-a/download",
      "合同.md",
      { preferResponseFilename: true },
    );
  });

  it("filters document formats before pagination without introducing personal folders", async () => {
    const user = userEvent.setup();
    mocks.listPage.mockResolvedValue({ items: [document], total: 23 });
    render(<PersonalLibraryPanel />);
    await user.click(await screen.findByTitle("2"));
    await user.click(screen.getByRole("combobox", { name: "筛选文件格式" }));
    await user.click(await screen.findByText("PDF"));
    expect(mocks.listPage).toHaveBeenLastCalledWith(
      "",
      0,
      20,
      undefined,
      expect.any(AbortSignal),
      undefined,
      undefined,
      "pdf",
    );
    expect(
      screen.queryByRole("button", { name: "新建文件夹" }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "移动：合同.md" }),
    ).not.toBeInTheDocument();
  });

  it("discards an old scope's pending mutation and dialog after switching agents", async () => {
    const user = userEvent.setup();
    const changed = vi.fn();
    let finish!: (value: unknown) => void;
    mocks.listPage.mockResolvedValue({ items: [document], total: 1 });
    mocks.move.mockImplementation(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    const { rerender } = render(
      <PersonalLibraryPanel
        requestContext={{ agentId: "agent-a" }}
        onDocumentChanged={changed}
      />,
    );
    await chooseAction(user, "重命名");
    await user.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "确 认" }),
    );
    mocks.listPage.mockResolvedValue({ items: [], total: 0 });
    rerender(
      <PersonalLibraryPanel
        requestContext={{ agentId: "agent-b" }}
        onDocumentChanged={changed}
      />,
    );
    await act(async () => finish(document));
    expect(changed).not.toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(mocks.listPage).toHaveBeenCalledTimes(2);
  });

  it("clears rows and dialogs immediately when the authenticated identity is cleared", async () => {
    const user = userEvent.setup();
    mocks.listPage
      .mockResolvedValueOnce({ items: [document], total: 1 })
      .mockResolvedValue({ items: [], total: 0 });
    render(<PersonalLibraryPanel requestContext={{ agentId: "agent-a" }} />);
    await chooseAction(user, "删除");
    act(() => clearAccessSession(false));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "合同.md" }),
    ).not.toBeInTheDocument();
  });

  it("shows extraction state and rebuilds the whole library across pages", async () => {
    const user = userEvent.setup();
    const guide = {
      ...document,
      name: "guide.pdf",
      relative_path: "guide.pdf",
    };
    const other = { ...guide, id: "doc-other", name: "other.pdf" };
    mocks.listPage.mockResolvedValue({ items: [guide], total: 21 });
    mocks.list.mockResolvedValue([guide, other]);
    mocks.indexStatus.mockResolvedValue([
      { document_id: "doc-a", status: "failed" },
    ]);
    mocks.rebuildIndex.mockResolvedValue([
      { document_id: "doc-a", status: "ready" },
      { document_id: "doc-other", status: "ready" },
    ]);
    render(<PersonalLibraryPanel requestContext={{ agentId: "agent-a" }} />);
    expect(await screen.findByText("解析失败")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "重建索引" }));
    expect(await screen.findByText("可检索")).toBeVisible();
    expect(screen.getByRole("button", { name: "guide.pdf" })).toBeVisible();
    expect(mocks.list).toHaveBeenCalledWith("", { agentId: "agent-a" });
    expect(mocks.rebuildIndex).toHaveBeenCalledWith(
      ["doc-a", "doc-other"],
      { agentId: "agent-a" },
      expect.any(AbortSignal),
    );
  });

  it("keeps documents openable when index status fails", async () => {
    const guide = {
      ...document,
      name: "guide.pdf",
      relative_path: "guide.pdf",
    };
    mocks.listPage.mockResolvedValue({ items: [guide], total: 1 });
    mocks.indexStatus.mockRejectedValue(new Error("index offline"));
    const onOpen = vi.fn();
    render(
      <PersonalLibraryPanel
        requestContext={{ agentId: "agent-a" }}
        onOpen={onOpen}
      />,
    );
    await userEvent.click(
      await screen.findByRole("button", { name: "guide.pdf" }),
    );
    expect(onOpen).toHaveBeenCalledWith({
      category: "library",
      agentId: "agent-a",
      stableId: "doc-a",
      relativePath: "guide.pdf",
    });
    expect(
      screen.getByText("索引状态暂不可用，仍可打开资料文件。"),
    ).toBeVisible();
  });

  it("refreshes queued indexes when the tab becomes visible and stops at a terminal status", async () => {
    let visible = false;
    const visibility = vi
      .spyOn(window.document, "visibilityState", "get")
      .mockImplementation(() => (visible ? "visible" : "hidden"));
    const captured = {
      ...document,
      relative_path: `${document.id}/${document.name}`,
      source_kind: "generated",
    };
    mocks.listPage.mockResolvedValue({ items: [captured], total: 1 });
    mocks.indexStatus
      .mockResolvedValueOnce([{ document_id: document.id, status: "pending" }])
      .mockResolvedValueOnce([{ document_id: document.id, status: "failed" }]);
    try {
      render(<PersonalLibraryPanel />);
      expect(await screen.findByText("待建立索引")).toBeInTheDocument();
      expect(
        screen.queryByText(captured.relative_path),
      ).not.toBeInTheDocument();
      expect(screen.getByText("智能体生成的")).toBeInTheDocument();
      act(() => window.document.dispatchEvent(new Event("visibilitychange")));
      expect(mocks.indexStatus).toHaveBeenCalledTimes(1);
      act(() => {
        visible = true;
        window.document.dispatchEvent(new Event("visibilitychange"));
      });
      expect(await screen.findByText("解析失败")).toBeInTheDocument();
      act(() => window.document.dispatchEvent(new Event("visibilitychange")));
      expect(mocks.indexStatus).toHaveBeenCalledTimes(2);
      expect(mocks.listPage).toHaveBeenCalledOnce();
    } finally {
      visibility.mockRestore();
    }
  });

  it("ignores rebuild response after switching agents", async () => {
    const guide = { ...document, name: "a.pdf", relative_path: "a.pdf" };
    let finish!: (value: unknown[]) => void;
    mocks.listPage
      .mockResolvedValueOnce({ items: [guide], total: 1 })
      .mockResolvedValueOnce({
        items: [{ ...guide, id: "doc-b", name: "b.pdf" }],
        total: 1,
      });
    mocks.list.mockResolvedValue([guide]);
    mocks.rebuildIndex.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    const { rerender } = render(
      <PersonalLibraryPanel requestContext={{ agentId: "agent-a" }} />,
    );
    await screen.findByRole("button", { name: "a.pdf" });
    await userEvent.click(screen.getByRole("button", { name: "重建索引" }));
    const signal = mocks.rebuildIndex.mock.calls[0][2];
    rerender(<PersonalLibraryPanel requestContext={{ agentId: "agent-b" }} />);
    await screen.findByRole("button", { name: "b.pdf" });
    expect(signal.aborted).toBe(true);
    await act(async () => finish([{ document_id: "doc-b", status: "ready" }]));
    expect(screen.queryByText("可检索")).not.toBeInTheDocument();
  });
});
