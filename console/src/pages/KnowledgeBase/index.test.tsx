import { renderWithProviders } from "@/test/common_setup";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Link, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { clearAuthToken, setApiAuthMode, setAuthToken } from "../../api/config";
import i18n from "../../i18n";
import {
  AUTHENTICATED_USER_ID_KEY,
  getUserScopedStorageKey,
} from "../../stores/identityStorage";
import KnowledgeBasePage from "./index";

vi.mock("../../features/files-workspace/AgentConfigPanel", () => ({
  default: () => null,
}));

const documentId = "e9130849-6037-49d5-a853-3dfdbca04bee";
const document = {
  id: documentId,
  name: "产品需求.md",
  relative_path: "产品需求.md",
  size: 144,
};

const agentStorage = getUserScopedStorageKey("qwenpaw-agent-storage");

beforeEach(async () => {
  await i18n.changeLanguage("zh");
  setApiAuthMode("multi_user");
  setAuthToken("owner-token");
  sessionStorage.setItem(
    agentStorage,
    JSON.stringify({ state: { selectedAgent: "agent-a" } }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
  clearAuthToken();
  setApiAuthMode("legacy");
  sessionStorage.removeItem(agentStorage);
});

function RouteInfo() {
  const location = useLocation();
  return (
    <output aria-label="current route">
      {location.pathname + location.search}
    </output>
  );
}

it("lists and opens user-owned files without using the selected Agent", async () => {
  const fetchMock = vi.fn().mockImplementation(async (url: string) => {
    if (url.includes("/page?"))
      return Response.json({ items: [document], total: 1 });
    if (url.includes("/text?"))
      return Response.json({ content: "# 本人文档内容" });
    if (url.endsWith(`/documents/${documentId}`))
      return Response.json(document);
    return Response.json([]);
  });
  vi.stubGlobal("fetch", fetchMock);
  const user = userEvent.setup();
  renderWithProviders(
    <>
      <KnowledgeBasePage />
      <RouteInfo />
    </>,
    { initialEntries: ["/knowledge-base"] },
  );

  expect(screen.getByRole("region", { name: "知识库" })).toBeVisible();
  expect(screen.getByRole("link", { name: "Agent 工作区" })).toHaveAttribute(
    "href",
    "/files",
  );
  expect(screen.queryByRole("tab", { name: "记忆" })).not.toBeInTheDocument();
  const documentButton = await screen.findByRole("button", {
    name: "产品需求.md",
  });
  act(() =>
    sessionStorage.setItem(
      agentStorage,
      JSON.stringify({ state: { selectedAgent: "agent-b" } }),
    ),
  );
  await user.click(documentButton);

  expect(
    await screen.findByRole("heading", { name: "本人文档内容" }),
  ).toBeVisible();
  const route = new URL(
    screen.getByLabelText("current route").textContent!,
    "http://localhost",
  );
  expect(route.pathname).toBe("/knowledge-base");
  expect(route.searchParams.get("stableId")).toBe(documentId);
  expect(route.searchParams.has("agentId")).toBe(false);
  expect(route.searchParams.has("item")).toBe(false);
  expect(fetchMock.mock.calls.map(([url]) => url)).toContain(
    `/api/console/personal-library/documents/${documentId}/text?offset=0&limit=65536`,
  );
  for (const [, options] of fetchMock.mock.calls) {
    expect(options.headers.get("Authorization")).toBe("Bearer owner-token");
    expect(options.headers.has("X-Agent-Id")).toBe(false);
  }
});

it("grants a specific document with downloads disabled by default, then revokes access", async () => {
  const recipient = "3d003036-d793-4fa5-88a3-d62096d18819";
  let granted = false;
  const fetchMock = vi
    .fn()
    .mockImplementation(async (url: string, options: RequestInit) => {
      if (url.includes("/page?"))
        return Response.json({ items: [document], total: 1 });
      if (url.includes("/candidates?query=zhang"))
        return Response.json([
          { user_id: recipient, username: "zhang", display_name: "张三" },
        ]);
      if (url.endsWith("/recipients"))
        return Response.json(
          granted
            ? [
                {
                  recipient_user_id: recipient,
                  version_id: "v1",
                  revoked_at: null,
                  allow_download: false,
                },
              ]
            : [],
        );
      if (url.endsWith("/grants") && options.method === "PUT") {
        granted = true;
        return Response.json({});
      }
      if (url.endsWith(`/grants/${recipient}`) && options.method === "DELETE") {
        granted = false;
        return new Response(null, { status: 204 });
      }
      return Response.json([]);
    });
  vi.stubGlobal("fetch", fetchMock);
  const user = userEvent.setup();
  renderWithProviders(<KnowledgeBasePage />, {
    initialEntries: ["/knowledge-base"],
  });
  await user.click(
    await screen.findByRole("button", { name: "分享：产品需求.md" }),
  );
  expect(
    await screen.findByRole("checkbox", { name: "允许下载原件" }),
  ).not.toBeChecked();
  await user.type(
    await screen.findByRole("combobox", { name: "选择用户" }),
    "zhang",
  );
  await user.click(await screen.findByText("张三 (zhang)"));
  await user.click(screen.getByRole("button", { name: "授予访问" }));
  const dialog = within(await screen.findByRole("dialog"));
  expect(
    await within(await dialog.findByRole("list")).findByText("张三 (zhang)"),
  ).toBeInTheDocument();
  expect(screen.queryByText(recipient)).not.toBeInTheDocument();
  expect(
    fetchMock.mock.calls.filter(([url]) => url.includes("/candidates?")),
  ).toHaveLength(1);
  expect(fetchMock).toHaveBeenCalledWith(
    `/api/knowledge-sharing/documents/${documentId}/grants`,
    expect.objectContaining({
      method: "PUT",
      body: JSON.stringify({
        recipient_user_id: recipient,
        allow_download: false,
      }),
    }),
  );
  await user.click(screen.getByRole("button", { name: "收回访问" }));
  expect(await screen.findByText("尚未分享")).toBeInTheDocument();
  expect(fetchMock).toHaveBeenCalledWith(
    `/api/knowledge-sharing/documents/${documentId}/grants/${recipient}`,
    expect.objectContaining({ method: "DELETE" }),
  );
});

it("opens a shared version's text without loading its original when downloads are forbidden", async () => {
  const versionId = "6e28e7d9-0f95-4de9-9731-ad20799c7361";
  const fetchMock = vi.fn().mockImplementation(async (url: string) => {
    if (url.endsWith("/received"))
      return Response.json([
        {
          id: versionId,
          document_id: documentId,
          name: "共享资料.pdf",
          allow_download: false,
        },
      ]);
    if (url.includes(`/versions/${versionId}/text`))
      return Response.json({ content: "已授权的文字", next_offset: null });
    return new Response(null, { status: 404 });
  });
  vi.stubGlobal("fetch", fetchMock);
  renderWithProviders(<KnowledgeBasePage />, {
    initialEntries: ["/knowledge-base?view=received"],
  });
  await userEvent.click(
    await screen.findByRole("button", { name: "共享资料.pdf" }),
  );
  expect(await screen.findByText("已授权的文字")).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "下载原件" }),
  ).not.toBeInTheDocument();
  expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([
    "/api/knowledge-sharing/received",
    `/api/knowledge-sharing/versions/${versionId}/text?offset=0&limit=65536`,
  ]);
});

const spaceId = "441838b2-472b-4f11-9b92-c926445c0954";
const folderId = "a918c7e1-62c5-4908-bda7-0d034dd49f73";
const secondSpaceId = "dbb92932-a732-4a54-bb46-0ddd2ebc66b6";
const versionId = "4d3398c3-88c8-49df-ad4f-8f9008302931";
const space = {
  id: spaceId,
  name: "产品资料库",
  visibility: "restricted",
  role: "manager",
  can_manage: true,
  can_upload: true,
  allow_reference: true,
  allow_download: false,
  allow_export: false,
  allow_reshare: false,
  document_count: 1,
};
const folder = {
  id: folderId,
  name: "受限方案",
  parent_id: null,
  restricted: true,
  can_manage: true,
  can_upload: true,
};
const scopedDocument = {
  ...document,
  space_id: spaceId,
  folder_id: folderId,
  name: "方案说明.md",
  status: "published",
  source_kind: "uploaded",
  updated_by_display_name: "李编辑",
  current_version_id: "v2",
  can_download: false,
  can_reference: true,
  can_edit: true,
  can_publish: true,
};

it("keeps the detail loading state on deep links instead of flashing the enterprise home", async () => {
  let finishSpaces!: (response: Response) => void;
  const fetchMock = vi.fn().mockImplementation(async (input: string) => {
    const url = new URL(input, "http://localhost");
    if (url.pathname === "/api/knowledge-spaces")
      return new Promise<Response>((resolve) => {
        finishSpaces = resolve;
      });
    if (url.pathname.endsWith("/folders")) return Response.json({ items: [] });
    return Response.json({ items: [], total: 0 });
  });
  vi.stubGlobal("fetch", fetchMock);
  renderWithProviders(<KnowledgeBasePage />, {
    initialEntries: [`/knowledge-base?view=enterprise&spaceId=${spaceId}`],
  });
  expect(
    screen.getByRole("region", { name: "正在加载知识库详情" }),
  ).toHaveAttribute("aria-busy", "true");
  expect(screen.queryByLabelText("搜索企业知识库")).not.toBeInTheDocument();
  await act(async () => finishSpaces(Response.json({ items: [space] })));
  expect(
    await screen.findByRole("region", { name: "产品资料库" }),
  ).toBeVisible();
  expect(screen.queryByLabelText("搜索企业知识库")).not.toBeInTheDocument();
  expect(screen.queryByRole("tree")).not.toBeInTheDocument();
});

it("resolves a removed space to the unavailable notice after loading finishes", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => Response.json({ items: [] })),
  );
  renderWithProviders(<KnowledgeBasePage />, {
    initialEntries: [`/knowledge-base?view=enterprise&spaceId=${spaceId}`],
  });
  expect(
    await screen.findByText(i18n.t("knowledge.locationUnavailable")),
  ).toBeVisible();
  expect(screen.getByLabelText("搜索企业知识库")).toBeInTheDocument();
  expect(
    screen.queryByRole("region", { name: "正在加载知识库详情" }),
  ).not.toBeInTheDocument();
});

it("creates a real space and enters its own supported directory", async () => {
  const spaces = [space];
  const folders: (typeof folder)[] = [];
  const fetchMock = vi
    .fn()
    .mockImplementation(async (input: string, options: RequestInit) => {
      const url = new URL(input, "http://localhost");
      if (url.pathname === "/api/knowledge-spaces") {
        if (options.method === "POST") {
          const data = JSON.parse(options.body as string);
          const created = { ...space, ...data, id: secondSpaceId };
          spaces.push(created);
          return Response.json(created);
        }
        return Response.json({
          items: spaces,
          can_create: true,
          can_open_enterprise: false,
          can_manage_groups: false,
        });
      }
      if (url.pathname.endsWith("/folders")) {
        if (options.method === "POST") {
          const created = { ...folder, ...JSON.parse(options.body as string) };
          folders.push(created);
          return Response.json(created);
        }
        return Response.json({ items: folders });
      }
      return Response.json({ items: [], total: 0 });
    });
  vi.stubGlobal("fetch", fetchMock);
  const user = userEvent.setup();
  renderWithProviders(
    <>
      <KnowledgeBasePage />
      <RouteInfo />
    </>,
    {
      initialEntries: ["/knowledge-base?view=enterprise"],
    },
  );
  expect(
    await screen.findByRole("button", { name: "产品资料库" }),
  ).toBeVisible();
  await user.click(screen.getByRole("button", { name: "新建知识库" }));
  const createSpace = within(await screen.findByRole("dialog"));
  await user.type(
    createSpace.getByRole("textbox", { name: "名称" }),
    "项目空间",
  );
  await user.click(createSpace.getByRole("button", { name: /^创\s*建$/ }));
  expect(await screen.findByRole("region", { name: "项目空间" })).toBeVisible();
  expect(screen.getByLabelText("current route").textContent).toContain(
    `spaceId=${secondSpaceId}`,
  );

  await user.click(await screen.findByRole("button", { name: "新建文件夹" }));
  const createFolder = within(await screen.findByRole("dialog"));
  await user.type(
    createFolder.getByRole("textbox", { name: "名称" }),
    "设计文档",
  );
  await user.click(
    createFolder.getByRole("checkbox", { name: "仅授权成员可访问此文件夹" }),
  );
  await user.click(createFolder.getByRole("button", { name: /^创\s*建$/ }));
  expect(await screen.findByRole("button", { name: "设计文档" })).toBeVisible();
  await waitFor(() =>
    expect(screen.getByLabelText("current route").textContent).toContain(
      `folderId=${folderId}`,
    ),
  );
  expect(fetchMock).toHaveBeenCalledWith(
    `/api/knowledge-spaces/${secondSpaceId}/folders`,
    expect.objectContaining({
      method: "POST",
      body: expect.stringContaining('"restricted":true'),
    }),
  );
});

it("uses resolved names and assigns a viewer to a specific folder", async () => {
  const memberId = "3d003036-d793-4fa5-88a3-d62096d18819";
  let saved = false;
  const fetchMock = vi
    .fn()
    .mockImplementation(async (input: string, options: RequestInit) => {
      const url = new URL(input, "http://localhost");
      if (url.pathname === "/api/knowledge-spaces")
        return Response.json({ items: [space] });
      if (url.pathname.endsWith("/folders"))
        return Response.json({ items: [folder] });
      if (url.pathname.endsWith("/member-candidates"))
        return Response.json({
          items: [{ id: memberId, display_name: "李四" }],
        });
      if (url.pathname.endsWith("/members")) {
        if (options.method === "PUT") {
          saved = true;
          return new Response(null, { status: 204 });
        }
        return Response.json({
          items: saved
            ? [
                {
                  principal_type: "user",
                  principal_id: memberId,
                  display_name: "李四",
                  role: "viewer",
                },
              ]
            : [],
        });
      }
      return Response.json({ items: [], total: 0 });
    });
  vi.stubGlobal("fetch", fetchMock);
  const user = userEvent.setup();
  renderWithProviders(<KnowledgeBasePage />, {
    initialEntries: [
      `/knowledge-base?view=enterprise&spaceId=${spaceId}&folderId=${folderId}`,
    ],
  });
  await user.click(await screen.findByRole("button", { name: "文件夹操作" }));
  await user.click(await screen.findByRole("menuitem", { name: "文件夹成员" }));
  const dialog = within(await screen.findByRole("dialog"));
  const submit = dialog.getByRole("button", { name: "保存成员权限" });
  expect(submit).toBeDisabled();
  await user.type(dialog.getByRole("combobox", { name: "选择用户" }), "li");
  await user.click(await screen.findByText("李四"));
  await user.click(submit);
  expect(
    await dialog.findByRole("button", { name: "李四" }),
  ).toBeInTheDocument();
  expect(fetchMock).toHaveBeenCalledWith(
    `/api/knowledge-spaces/${spaceId}/folders/${folderId}/members`,
    expect.objectContaining({
      method: "PUT",
      body: JSON.stringify({
        principal_type: "user",
        principal_id: memberId,
        role: "viewer",
      }),
    }),
  );
});

it("opens a fixed enterprise version, resolves its current folder and keeps original download closed", async () => {
  const fetchMock = vi.fn().mockImplementation(async (input: string) => {
    const url = new URL(input, "http://localhost");
    if (url.pathname === "/api/knowledge-spaces")
      return Response.json({ items: [space] });
    if (url.pathname.endsWith("/folders"))
      return Response.json({ items: [folder] });
    if (url.pathname.endsWith("/text"))
      return Response.json({ content: "已发布的历史正文" });
    if (url.pathname.endsWith(`/documents/${documentId}`)) {
      return Response.json({
        ...scopedDocument,
        version_id: versionId,
        permission_source: "folder",
      });
    }
    if (url.pathname.endsWith("/versions"))
      return Response.json([
        {
          id: versionId,
          name: "历史方案.md",
          current: false,
          pending: false,
          version_status: "published",
        },
      ]);
    return Response.json({ items: [scopedDocument], total: 1 });
  });
  vi.stubGlobal("fetch", fetchMock);
  const user = userEvent.setup();
  renderWithProviders(
    <>
      <KnowledgeBasePage />
      <RouteInfo />
    </>,
    {
      initialEntries: [
        `/knowledge-base?view=enterprise&documentId=${documentId}&versionId=${versionId}`,
      ],
    },
  );
  expect(await screen.findByText("已发布的历史正文")).toBeVisible();
  expect(screen.getByLabelText("current route").textContent).toContain(
    `folderId=${folderId}`,
  );
  expect(
    screen.queryByRole("button", { name: "下载原件" }),
  ).not.toBeInTheDocument();
  await user.click(screen.getByRole("tab", { name: "权限" }));
  expect(await screen.findByText(/来自文件夹「受限方案」/)).toBeVisible();
  await user.click(screen.getByRole("tab", { name: "版本" }));
  expect(
    await screen.findByRole("button", { name: "历史方案.md" }),
  ).toBeVisible();
  expect(
    fetchMock.mock.calls.every(([url]) => !String(url).includes("/download")),
  ).toBe(true);
});

it("shows only an access request for a discoverable space", async () => {
  const fetchMock = vi.fn().mockImplementation(async (input: string) => {
    if (input.endsWith("/access-requests"))
      return Response.json({ id: "request-1", status: "pending" });
    if (input === "/api/knowledge-spaces")
      return Response.json({
        items: [
          {
            id: spaceId,
            name: "可申请空间",
            role: null,
            visibility: "restricted",
            can_request: true,
          },
        ],
        can_create: false,
        can_manage_groups: false,
      });
    return new Response(null, { status: 404 });
  });
  vi.stubGlobal("fetch", fetchMock);
  const user = userEvent.setup();
  renderWithProviders(<KnowledgeBasePage />, {
    initialEntries: [`/knowledge-base?view=enterprise&spaceId=${spaceId}`],
  });
  expect(await screen.findByText("可申请空间")).toBeVisible();
  expect(screen.getByRole("button", { name: "可申请空间" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "申请访问" }));
  const dialog = within(await screen.findByRole("dialog"));
  await user.type(
    dialog.getByRole("textbox", { name: "申请理由（可选）" }),
    "核对方案",
  );
  await user.click(dialog.getByRole("button", { name: "提交申请" }));
  expect(
    await screen.findByRole("button", { name: "申请已提交" }),
  ).toBeDisabled();
  expect(
    fetchMock.mock.calls.every(([url]) => !String(url).includes("/folders")),
  ).toBe(true);
});

it("restores a document after menu navigation for the same user only", async () => {
  const firstUser = "knowledge-restore-a";
  const secondUser = "knowledge-restore-b";
  localStorage.setItem(AUTHENTICATED_USER_ID_KEY, firstUser);
  try {
    const fetchMock = vi.fn().mockImplementation(async (input: string) => {
      const url = new URL(input, "http://localhost");
      if (url.pathname === "/api/knowledge-spaces")
        return Response.json({ items: [space] });
      if (url.pathname.endsWith("/folders"))
        return Response.json({ items: [folder] });
      if (url.pathname.endsWith("/text"))
        return Response.json({ content: "恢复的正文" });
      if (url.pathname.endsWith(`/documents/${documentId}`))
        return Response.json(scopedDocument);
      if (url.pathname.endsWith("/personal-library/index"))
        return Response.json([]);
      return Response.json({ items: [], total: 0 });
    });
    vi.stubGlobal("fetch", fetchMock);
    const user = userEvent.setup();
    const start = `/knowledge-base?view=enterprise&spaceId=${spaceId}&folderId=${folderId}&documentId=${documentId}`;
    renderWithProviders(
      <>
        <Link to="/knowledge-base">知识库入口</Link>
        <Link to="/inbox">收件箱入口</Link>
        <RouteInfo />
        <Routes>
          <Route path="/knowledge-base" element={<KnowledgeBasePage />} />
          <Route path="/inbox" element={<p>收件箱页面</p>} />
        </Routes>
      </>,
      { initialEntries: [start] },
    );
    expect(await screen.findByText("恢复的正文")).toBeVisible();
    await user.click(screen.getByRole("link", { name: "收件箱入口" }));
    expect(await screen.findByText("收件箱页面")).toBeVisible();
    await user.click(screen.getByRole("link", { name: "知识库入口" }));
    expect(await screen.findByText("恢复的正文")).toBeVisible();
    expect(screen.getByLabelText("current route")).toHaveTextContent(start);

    await user.click(screen.getByRole("link", { name: "收件箱入口" }));
    localStorage.setItem(AUTHENTICATED_USER_ID_KEY, secondUser);
    await user.click(screen.getByRole("link", { name: "知识库入口" }));
    expect(
      await screen.findByRole("tab", { name: "我的知识", selected: true }),
    ).toBeVisible();
    expect(screen.queryByText("恢复的正文")).not.toBeInTheDocument();
  } finally {
    localStorage.removeItem(AUTHENTICATED_USER_ID_KEY);
    for (const id of [firstUser, secondUser]) {
      sessionStorage.removeItem(
        getUserScopedStorageKey("knowledge-base-location", id),
      );
    }
  }
});

it("flattens old personal folder links without changing original documents or stable previews", async () => {
  const ownedId = "569ee412-0b0a-4f86-ae41-adbc36ab03c2";
  const fetchMock = vi.fn().mockImplementation(async (input: string) => {
    const url = new URL(input, "http://localhost");
    if (url.pathname.endsWith("/page"))
      return Response.json({
        items: [
          {
            ...document,
            folder_id: ownedId,
            relative_path: "现有资料/产品需求.md",
          },
        ],
        total: 1,
      });
    if (url.pathname.endsWith("/index")) return Response.json([]);
    if (url.pathname.endsWith("/text"))
      return Response.json({ content: "# 原有文档" });
    if (url.pathname.endsWith(`/documents/${documentId}`))
      return Response.json(document);
    return new Response(null, { status: 404 });
  });
  vi.stubGlobal("fetch", fetchMock);
  const user = userEvent.setup();
  renderWithProviders(
    <>
      <KnowledgeBasePage />
      <RouteInfo />
    </>,
    {
      initialEntries: [
        `/knowledge-base?view=owned&folderId=${ownedId}&stableId=${documentId}&category=library`,
      ],
    },
  );
  expect(
    await screen.findByRole("heading", { name: "原有文档" }),
  ).toBeVisible();
  expect(screen.getByLabelText("current route")).toHaveTextContent(
    `stableId=${documentId}`,
  );
  expect(screen.getByLabelText("current route")).not.toHaveTextContent(
    "folderId=",
  );
  await user.click(screen.getByRole("button", { name: "返回列表" }));
  expect(
    await screen.findByRole("button", { name: "产品需求.md" }),
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "新建文件夹" }),
  ).not.toBeInTheDocument();
  expect(screen.queryByRole("tree")).not.toBeInTheDocument();
  expect(screen.queryByText("现有资料/产品需求.md")).not.toBeInTheDocument();
  expect(
    fetchMock.mock.calls.every(
      ([url]) => !String(url).includes("personal-knowledge-folders"),
    ),
  ).toBe(true);
  expect(
    fetchMock.mock.calls.every(
      ([, options]) => !options.headers.get("X-Agent-Id"),
    ),
  ).toBe(true);
});
