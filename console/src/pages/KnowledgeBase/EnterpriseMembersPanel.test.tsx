import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { App, ConfigProvider } from "antd";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { clearAccessSession } from "../../api/authSession";
import { ApiRequestError } from "../../api/request";
import i18n from "../../i18n";
import EnterpriseMembersPanel from "./EnterpriseMembersDialog";

const api = vi.hoisted(() => ({
  members: vi.fn(),
  member: vi.fn(),
  removeMember: vi.fn(),
  deleteMember: vi.fn(),
  candidates: vi.fn(),
  groups: vi.fn(),
  groupMembers: vi.fn(),
  groupGrants: vi.fn(),
  grantGroup: vi.fn(),
  revokeGroup: vi.fn(),
}));
vi.mock("../../api/modules/knowledge", () => ({
  enterpriseKnowledgeApi: api,
  knowledgeSharingApi: { candidates: api.candidates },
  knowledgeSpacesApi: { groups: api.groups, groupMembers: api.groupMembers },
}));
const manager = {
  user_id: "11111111-1111-1111-1111-111111111111",
  username: "admin",
  display_name: "李主管",
  role: "manager",
  enabled: true,
  updated_at: "2026-11-29T08:00:00Z",
  state_version: "manager-v1",
};
const member = {
  user_id: "22222222-2222-2222-2222-222222222222",
  username: "zhangsan",
  display_name: "张三",
  role: "member",
  enabled: true,
  state_version: "member-v1",
};
const removed = {
  user_id: "33333333-3333-3333-3333-333333333333",
  display_name: "李四",
  role: "member",
  enabled: false,
  state_version: "removed-v1",
};
const candidate = {
  user_id: "44444444-4444-4444-4444-444444444444",
  username: "wangwu",
  display_name: "王五",
};
const group = {
  id: "55555555-5555-5555-5555-555555555555",
  name: "产品团队",
  member_count: 2,
};
const grant = {
  group_id: group.id,
  name: group.name,
  member_count: 2,
  role: "member",
  state_version: "group-grant-v1",
};
function renderPanel(canDelete = true, canGroupGrant = false) {
  return render(
    <ConfigProvider theme={{ token: { motion: false } }}>
      <App>
        <EnterpriseMembersPanel
          canDelete={canDelete}
          canGroupGrant={canGroupGrant}
          extraActions={<button>建库规则</button>}
        />
      </App>
    </ConfigProvider>,
  );
}

async function chooseRole(dialog: ReturnType<typeof within>, role: string) {
  fireEvent.mouseDown(dialog.getByRole("combobox", { name: "企业知识角色" }));
  const options = screen.getAllByText(role);
  fireEvent.click(options[options.length - 1]);
}

async function openGroupEditor(user: ReturnType<typeof userEvent.setup>) {
  renderPanel(true, true);
  await screen.findByText("李主管");
  await user.click(screen.getByRole("button", { name: "新增成员" }));
  const dialog = within(screen.getByRole("dialog", { name: "新增成员" }));
  await waitFor(() =>
    expect(dialog.getByRole("radio", { name: "用户组" })).toBeEnabled(),
  );
  await user.click(
    dialog.getByRole("radio", { name: "用户组" }).closest("label")!,
  );
  return dialog;
}

async function chooseGroup(
  dialog: ReturnType<typeof within>,
  user: ReturnType<typeof userEvent.setup>,
) {
  await waitFor(() =>
    expect(dialog.getByRole("combobox", { name: "选择用户组" })).toBeEnabled(),
  );
  fireEvent.mouseDown(dialog.getByRole("combobox", { name: "选择用户组" }));
  await user.click(await screen.findByText(group.name));
}

describe("EnterpriseMembersPanel", () => {
  beforeEach(async () => {
    await i18n.changeLanguage("zh");
    Object.values(api).forEach((mock) => mock.mockReset());
    api.members.mockResolvedValue([manager, member, removed]);
    api.member.mockResolvedValue(member);
    api.removeMember.mockResolvedValue(undefined);
    api.deleteMember.mockResolvedValue(undefined);
    api.candidates.mockResolvedValue([candidate]);
    api.groups.mockResolvedValue({ items: [group], can_manage: true });
    api.groupMembers.mockResolvedValue({ items: [member] });
    api.groupGrants.mockResolvedValue({ items: [], can_manage: true });
    api.grantGroup.mockResolvedValue(grant);
    api.revokeGroup.mockResolvedValue(undefined);
  });

  it("shows a readable member table with direct actions and searchable names and accounts", async () => {
    renderPanel();
    expect(await screen.findByText("李主管")).toBeVisible();
    expect(screen.getByText("admin")).toBeVisible();
    expect(screen.getByRole("button", { name: "建库规则" })).toBeVisible();
    expect(screen.queryByText(manager.user_id)).not.toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "恢复成员：李四" }),
    ).toBeVisible();
    fireEvent.change(screen.getByRole("textbox", { name: "搜索成员姓名" }), {
      target: { value: "ZHANGSAN" },
    });
    expect(screen.getByText("张三")).toBeVisible();
    expect(screen.queryByText("李主管")).not.toBeInTheDocument();
    fireEvent.change(screen.getByRole("textbox", { name: "搜索成员姓名" }), {
      target: { value: "不存在" },
    });
    expect(screen.getByText("没有匹配的成员")).toBeVisible();
    expect(api.members).toHaveBeenCalledTimes(1);
  });

  it("filters member status and knowledge role independently", async () => {
    renderPanel();
    await screen.findByText("李主管");
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "筛选成员状态" }));
    const inactiveOptions = screen.getAllByText("未生效");
    fireEvent.click(inactiveOptions[inactiveOptions.length - 1]);
    expect(screen.getByText("李四")).toBeVisible();
    expect(screen.queryByText("张三")).not.toBeInTheDocument();
    fireEvent.mouseDown(
      screen.getByRole("combobox", { name: "筛选企业知识角色" }),
    );
    const managerOptions = screen.getAllByText("企业知识管理员");
    fireEvent.click(managerOptions[managerOptions.length - 1]);
    expect(screen.getByText("没有匹配的成员")).toBeVisible();
  });

  it("does not use UUIDs as unnamed member labels and handles empty lists", async () => {
    api.members
      .mockResolvedValueOnce([
        { user_id: member.user_id, role: "member", enabled: true },
      ])
      .mockResolvedValue([]);
    renderPanel();
    expect(await screen.findByText("未设置名称")).toBeVisible();
    expect(screen.queryByText(member.user_id)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "刷新成员" }));
    expect(await screen.findByText("暂无企业知识成员")).toBeVisible();
    expect(screen.getByRole("button", { name: "新增成员" })).toBeEnabled();
  });

  it("adds a selected nickname through the scoped candidate picker then refreshes and closes", async () => {
    const user = userEvent.setup();
    api.candidates.mockResolvedValue([candidate, manager]);
    renderPanel();
    await screen.findByText("李主管");
    await user.click(screen.getByRole("button", { name: "新增成员" }));
    const dialog = within(screen.getByRole("dialog", { name: "新增成员" }));
    expect(dialog.getByRole("button", { name: "确认保存" })).toBeDisabled();
    await user.type(dialog.getByRole("combobox", { name: "选择用户" }), "王五");
    await user.click(await screen.findByText("王五 (wangwu)"));
    expect(screen.queryByText("李主管 (admin)")).not.toBeInTheDocument();
    api.members.mockResolvedValue([
      manager,
      member,
      removed,
      { ...candidate, role: "member", enabled: true },
    ]);
    await user.click(dialog.getByRole("button", { name: "确认保存" }));
    await waitFor(() =>
      expect(api.member).toHaveBeenCalledWith(candidate.user_id, "member", {
        mode: "add",
      }),
    );
    expect(await screen.findByText("王五")).toBeVisible();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("confirms role changes and keeps rejected edits without optimistically updating the table", async () => {
    const user = userEvent.setup();
    let reject!: (error: unknown) => void;
    api.member.mockImplementation(
      () =>
        new Promise((_resolve, rejectPromise) => {
          reject = rejectPromise;
        }),
    );
    renderPanel();
    await user.click(
      await screen.findByRole("button", { name: "编辑成员权限：李主管" }),
    );
    const dialog = within(screen.getByRole("dialog", { name: "编辑成员权限" }));
    await chooseRole(dialog, "成员");
    await waitFor(() =>
      expect(
        dialog.getByText(
          "将企业知识角色从「企业知识管理员」调整为「成员」，确认保存后生效。",
        ),
      ).toBeVisible(),
    );
    await user.dblClick(dialog.getByRole("button", { name: "确认保存" }));
    expect(api.member).toHaveBeenCalledTimes(1);
    expect(api.member).toHaveBeenCalledWith(manager.user_id, "member", {
      mode: "edit",
      expected_version: manager.state_version,
    });
    await act(async () =>
      reject(new ApiRequestError("至少保留一名企业知识管理员。", 409)),
    );
    expect(
      await dialog.findByText("至少保留一名企业知识管理员。"),
    ).toBeVisible();
    expect(
      within(screen.getByRole("table")).getByText("企业知识管理员"),
    ).toBeVisible();
    expect(api.members).toHaveBeenCalledTimes(1);
  });

  it("supports restoring a removed member using the existing membership API", async () => {
    renderPanel();
    fireEvent.click(
      await screen.findByRole("button", { name: "恢复成员：李四" }),
    );
    const dialog = within(screen.getByRole("dialog", { name: "恢复成员" }));
    api.members.mockResolvedValue([
      manager,
      member,
      { ...removed, enabled: true },
    ]);
    fireEvent.click(dialog.getByRole("button", { name: "确认保存" }));
    await waitFor(() =>
      expect(api.member).toHaveBeenCalledWith(removed.user_id, "member", {
        mode: "restore",
        expected_version: removed.state_version,
      }),
    );
    expect(
      await screen.findByRole("button", { name: "编辑成员权限：李四" }),
    ).toBeEnabled();
  });

  it("requires removal confirmation and keeps the dialog when the server rejects it", async () => {
    renderPanel();
    fireEvent.click(
      await screen.findByRole("button", { name: "移除成员：张三" }),
    );
    const dialog = within(screen.getByRole("dialog", { name: "移除成员" }));
    await waitFor(() =>
      expect(dialog.getByText(/确认将「张三」移出/)).toBeVisible(),
    );
    expect(api.removeMember).not.toHaveBeenCalled();
    api.removeMember.mockRejectedValueOnce(
      new ApiRequestError("没有管理企业成员的权限。", 403),
    );
    fireEvent.click(dialog.getByRole("button", { name: "确认移除" }));
    expect(await dialog.findByText("没有管理企业成员的权限。")).toBeVisible();
    expect(api.removeMember).toHaveBeenCalledWith(member.user_id);
    expect(
      screen.getByRole("button", { name: "移除成员：张三" }),
    ).toBeEnabled();
    api.members.mockResolvedValue([
      manager,
      { ...member, enabled: false },
      removed,
    ]);
    fireEvent.click(dialog.getByRole("button", { name: "确认移除" }));
    expect(
      await screen.findByRole("button", { name: "恢复成员：张三" }),
    ).toBeEnabled();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it.each([
    { change: "removed", current: { ...manager, enabled: false } },
    { change: "role changed", current: { ...manager, role: "member" } },
    {
      change: "version changed",
      current: { ...manager, state_version: "manager-v2" },
    },
    {
      change: "updated",
      current: { ...manager, updated_at: "2026-12-01T08:00:00Z" },
    },
    { change: "deleted", current: null },
  ])(
    "rejects stale edits when the member was $change elsewhere",
    async ({ current }) => {
      renderPanel();
      fireEvent.click(
        await screen.findByRole("button", { name: "编辑成员权限：李主管" }),
      );
      const dialog = within(
        screen.getByRole("dialog", { name: "编辑成员权限" }),
      );
      api.members.mockResolvedValue(
        current ? [current, member, removed] : [member, removed],
      );
      fireEvent(document, new Event("visibilitychange"));
      await waitFor(() =>
        expect(
          dialog.getByText("成员状态已变化，请关闭弹窗后重试。"),
        ).toBeVisible(),
      );
      expect(dialog.getByRole("button", { name: "确认保存" })).toBeDisabled();
      expect(api.member).not.toHaveBeenCalled();
    },
  );

  it("does not downgrade a newly selected user who was added elsewhere", async () => {
    const user = userEvent.setup();
    renderPanel();
    await screen.findByText("李主管");
    await user.click(screen.getByRole("button", { name: "新增成员" }));
    const dialog = within(screen.getByRole("dialog", { name: "新增成员" }));
    await user.type(dialog.getByRole("combobox", { name: "选择用户" }), "王五");
    await user.click(await screen.findByText("王五 (wangwu)"));
    api.members.mockResolvedValue([
      manager,
      member,
      removed,
      { ...candidate, enabled: true, role: "manager" },
    ]);
    fireEvent(document, new Event("visibilitychange"));
    await waitFor(() =>
      expect(
        dialog.getByText("成员状态已变化，请关闭弹窗后重试。"),
      ).toBeVisible(),
    );
    expect(dialog.getByRole("button", { name: "确认保存" })).toBeDisabled();
    expect(api.member).not.toHaveBeenCalled();
  });

  it("does not restore an old removed-member snapshot after it has been deleted", async () => {
    renderPanel();
    fireEvent.click(
      await screen.findByRole("button", { name: "恢复成员：李四" }),
    );
    const dialog = within(screen.getByRole("dialog", { name: "恢复成员" }));
    expect(
      dialog.getByText("恢复后将重新启用此成员原有的企业知识授权。"),
    ).toBeInTheDocument();
    api.members.mockResolvedValue([manager, member]);
    fireEvent(document, new Event("visibilitychange"));
    await waitFor(() =>
      expect(
        dialog.getByText("成员状态已变化，请关闭弹窗后重试。"),
      ).toBeVisible(),
    );
    expect(dialog.getByRole("button", { name: "确认保存" })).toBeDisabled();
    expect(api.member).not.toHaveBeenCalled();
  });

  it("only permits deletion of removed memberships and disables it until the database capability is available", async () => {
    const user = userEvent.setup();
    renderPanel(false);
    const button = await screen.findByRole("button", {
      name: "删除成员记录：李四",
    });
    expect(button).toBeDisabled();
    expect(
      screen.queryByRole("button", { name: "删除成员记录：张三" }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "恢复成员：李四" }),
    ).toBeEnabled();
    await user.hover(button.parentElement!);
    expect(await screen.findByRole("tooltip")).toHaveTextContent(
      "完成数据库升级后可删除成员记录，请联系管理员完成更新。",
    );
    expect(api.deleteMember).not.toHaveBeenCalled();
  });

  it("requires a separate deletion confirmation and prevents repeat submissions until the server completes", async () => {
    const user = userEvent.setup();
    let complete!: () => void;
    api.deleteMember.mockImplementation(
      () =>
        new Promise<void>((resolve) => {
          complete = resolve;
        }),
    );
    renderPanel();
    fireEvent.click(
      await screen.findByRole("button", { name: "删除成员记录：李四" }),
    );
    const dialog = within(screen.getByRole("dialog", { name: "删除成员记录" }));
    expect(
      dialog.getByText(/平台账号、知识文件和历史记录将保留/),
    ).toBeInTheDocument();
    expect(api.deleteMember).not.toHaveBeenCalled();
    await user.dblClick(dialog.getByRole("button", { name: "确认删除" }));
    expect(api.deleteMember).toHaveBeenCalledTimes(1);
    expect(api.deleteMember).toHaveBeenCalledWith(removed.user_id);
    expect(
      within(screen.getByRole("table")).getByText("李四"),
    ).toBeInTheDocument();
    api.members.mockResolvedValue([manager, member]);
    await act(async () => complete());
    await waitFor(() =>
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument(),
    );
    expect(screen.queryByText("李四")).not.toBeInTheDocument();
    expect(api.removeMember).not.toHaveBeenCalled();
  });

  it("keeps failed deletion reviewable when ownership must first be transferred", async () => {
    api.deleteMember.mockRejectedValue(
      new ApiRequestError("请先交接知识库「产品资料」后再删除成员记录。", 409),
    );
    renderPanel();
    fireEvent.click(
      await screen.findByRole("button", { name: "删除成员记录：李四" }),
    );
    const dialog = within(screen.getByRole("dialog", { name: "删除成员记录" }));
    fireEvent.click(dialog.getByRole("button", { name: "确认删除" }));
    await waitFor(() =>
      expect(
        dialog.getByText("请先交接知识库「产品资料」后再删除成员记录。"),
      ).toBeVisible(),
    );
    expect(
      within(screen.getByRole("table")).getByText("李四"),
    ).toBeInTheDocument();
    expect(api.members).toHaveBeenCalledTimes(1);
    expect(dialog.getByRole("button", { name: "确认删除" })).toBeEnabled();
  });

  it("blocks an open deletion confirmation after the member is restored elsewhere", async () => {
    renderPanel();
    fireEvent.click(
      await screen.findByRole("button", { name: "删除成员记录：李四" }),
    );
    const dialog = within(screen.getByRole("dialog", { name: "删除成员记录" }));
    api.members.mockResolvedValue([
      manager,
      member,
      { ...removed, enabled: true },
    ]);
    fireEvent(document, new Event("visibilitychange"));
    await waitFor(() =>
      expect(
        dialog.getByText("成员状态已变化，请关闭弹窗后重试。"),
      ).toBeVisible(),
    );
    expect(dialog.getByRole("button", { name: "确认删除" })).toBeDisabled();
    expect(api.deleteMember).not.toHaveBeenCalled();
  });

  it("blocks an open deletion confirmation when its capability is revoked", async () => {
    const view = renderPanel();
    fireEvent.click(
      await screen.findByRole("button", { name: "删除成员记录：李四" }),
    );
    view.rerender(
      <ConfigProvider theme={{ token: { motion: false } }}>
        <App>
          <EnterpriseMembersPanel
            canDelete={false}
            extraActions={<button>建库规则</button>}
          />
        </App>
      </ConfigProvider>,
    );
    const dialog = within(screen.getByRole("dialog", { name: "删除成员记录" }));
    expect(dialog.getByRole("button", { name: "确认删除" })).toBeDisabled();
    expect(
      dialog.getByText(
        "完成数据库升级后可删除成员记录，请联系管理员完成更新。",
      ),
    ).toBeInTheDocument();
    expect(api.deleteMember).not.toHaveBeenCalled();
  });

  it("ignores deletion completion from a previous identity", async () => {
    let complete!: () => void;
    api.deleteMember.mockImplementation(
      () =>
        new Promise<void>((resolve) => {
          complete = resolve;
        }),
    );
    renderPanel();
    fireEvent.click(
      await screen.findByRole("button", { name: "删除成员记录：李四" }),
    );
    fireEvent.click(
      within(screen.getByRole("dialog", { name: "删除成员记录" })).getByRole(
        "button",
        { name: "确认删除" },
      ),
    );
    api.members.mockResolvedValue([]);
    act(() => clearAccessSession());
    expect(await screen.findByText("暂无企业知识成员")).toBeVisible();
    await act(async () => complete());
    expect(api.members).toHaveBeenCalledTimes(2);
    expect(screen.queryByText("企业成员记录已删除")).not.toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("revalidates members after returning to the tab and removes stale rows on permission denial", async () => {
    renderPanel();
    await screen.findByText("李主管");
    api.members.mockRejectedValue(
      new ApiRequestError("没有管理企业成员的权限。", 403),
    );
    fireEvent(document, new Event("visibilitychange"));
    expect(await screen.findByText("没有管理企业成员的权限。")).toBeVisible();
    expect(screen.queryByText("李主管")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "新增成员" }),
    ).not.toBeInTheDocument();
  });

  it("aborts old identity reads and ignores late results", async () => {
    let resolveOld!: (value: unknown) => void;
    api.members
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveOld = resolve;
          }),
      )
      .mockResolvedValue([]);
    renderPanel();
    const signal = api.members.mock.calls[0][0] as AbortSignal;
    act(() => clearAccessSession());
    expect(signal.aborted).toBe(true);
    expect(await screen.findByText("暂无企业知识成员")).toBeVisible();
    await act(async () => resolveOld([manager]));
    expect(screen.queryByText("李主管")).not.toBeInTheDocument();
  });

  it("does not let an old identity mutation close or refresh the next identity panel", async () => {
    let resolveOld!: (value: unknown) => void;
    api.member.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveOld = resolve;
        }),
    );
    renderPanel();
    fireEvent.click(
      await screen.findByRole("button", { name: "恢复成员：李四" }),
    );
    fireEvent.click(
      within(screen.getByRole("dialog", { name: "恢复成员" })).getByRole(
        "button",
        { name: "确认保存" },
      ),
    );
    api.members.mockResolvedValue([]);
    act(() => clearAccessSession());
    expect(await screen.findByText("暂无企业知识成员")).toBeVisible();
    await act(async () => resolveOld(removed));
    expect(api.members).toHaveBeenCalledTimes(2);
    expect(screen.queryByText("成员权限已更新")).not.toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("keeps individual membership available when continuous group grants are unavailable", async () => {
    const user = userEvent.setup();
    renderPanel();
    await screen.findByText("李主管");
    await user.click(screen.getByRole("button", { name: "新增成员" }));
    const dialog = within(screen.getByRole("dialog", { name: "新增成员" }));
    expect(dialog.getByRole("radio", { name: "用户组" })).toBeDisabled();
    expect(dialog.getByRole("combobox", { name: "选择用户" })).toBeEnabled();
    await waitFor(() =>
      expect(
        dialog.getByText(
          "完成数据库升级后可按用户组授权，请联系管理员完成更新。",
        ),
      ).toBeVisible(),
    );
    expect(api.groups).not.toHaveBeenCalled();
    expect(api.groupGrants).not.toHaveBeenCalled();
  });

  it("grants a selected group continuously without copying individual memberships", async () => {
    const user = userEvent.setup();
    const dialog = await openGroupEditor(user);
    expect(
      dialog.getByRole("combobox", { name: "企业知识角色" }),
    ).toBeDisabled();
    await chooseGroup(dialog, user);
    expect(dialog.getByText("2 位成员")).toBeInTheDocument();
    api.groupGrants.mockResolvedValue({ items: [grant], can_manage: true });
    await user.click(dialog.getByRole("button", { name: "确认授权" }));
    await waitFor(() => expect(api.grantGroup).toHaveBeenCalledWith(group.id));
    expect(api.member).not.toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    await user.click(screen.getByRole("tab", { name: "用户组授权" }));
    expect(
      await screen.findByRole("button", { name: "查看组成员：产品团队" }),
    ).toBeEnabled();
  });

  it("reports group-loading failure, retries, and allows authorization of an empty group", async () => {
    const user = userEvent.setup();
    api.groups
      .mockRejectedValueOnce(new ApiRequestError("用户组暂时无法加载。", 503))
      .mockResolvedValue({
        items: [{ ...group, member_count: 0 }],
        can_manage: true,
      });
    const dialog = await openGroupEditor(user);
    expect(await dialog.findByText("用户组暂时无法加载。")).toBeVisible();
    expect(dialog.getByRole("button", { name: "确认授权" })).toBeDisabled();
    await user.click(dialog.getByRole("button", { name: "重新加载" }));
    await chooseGroup(dialog, user);
    expect(dialog.getByText("0 位成员")).toBeInTheDocument();
    await user.click(dialog.getByRole("button", { name: "确认授权" }));
    expect(api.grantGroup).toHaveBeenCalledWith(group.id);
  });

  it("distinguishes a valid empty group catalog from a failed request", async () => {
    const user = userEvent.setup();
    api.groups.mockResolvedValue({ items: [], can_manage: true });
    const dialog = await openGroupEditor(user);
    expect(await dialog.findByText("暂无可选择的用户组")).toBeVisible();
    expect(dialog.getByRole("button", { name: "确认授权" })).toBeDisabled();
    expect(
      dialog.queryByRole("button", { name: "重新加载" }),
    ).not.toBeInTheDocument();
    expect(api.grantGroup).not.toHaveBeenCalled();
  });

  it("aborts group candidate reads when switching back to a user", async () => {
    const user = userEvent.setup();
    let complete!: (value: unknown) => void;
    api.groups.mockImplementation(
      () =>
        new Promise((resolve) => {
          complete = resolve;
        }),
    );
    const dialog = await openGroupEditor(user);
    const signal = api.groups.mock.calls[0][0] as AbortSignal;
    await user.click(
      dialog.getByRole("radio", { name: "用户" }).closest("label")!,
    );
    expect(signal.aborted).toBe(true);
    await act(async () => complete({ items: [group], can_manage: true }));
    expect(dialog.getByRole("combobox", { name: "选择用户" })).toBeEnabled();
    expect(
      dialog.queryByRole("combobox", { name: "选择用户组" }),
    ).not.toBeInTheDocument();
    expect(api.grantGroup).not.toHaveBeenCalled();
  });

  it("retains rejected group authorization and blocks a selection granted elsewhere", async () => {
    const user = userEvent.setup();
    api.grantGroup.mockRejectedValue(
      new ApiRequestError("该用户组已经获得企业成员授权。", 409),
    );
    const dialog = await openGroupEditor(user);
    await chooseGroup(dialog, user);
    await user.click(dialog.getByRole("button", { name: "确认授权" }));
    expect(
      await dialog.findByText("该用户组已经获得企业成员授权。"),
    ).toBeVisible();
    api.groupGrants.mockResolvedValue({ items: [grant], can_manage: true });
    fireEvent(document, new Event("visibilitychange"));
    expect(
      await dialog.findByText("用户组或授权状态已变化，请重新选择。"),
    ).toBeVisible();
    expect(dialog.getByRole("button", { name: "确认授权" })).toBeDisabled();
    expect(api.grantGroup).toHaveBeenCalledTimes(1);
  });

  it("disables a chosen group after candidate-management permission is withdrawn", async () => {
    const user = userEvent.setup();
    const dialog = await openGroupEditor(user);
    await chooseGroup(dialog, user);
    api.groups.mockResolvedValue({ items: [], can_manage: false });
    fireEvent(document, new Event("visibilitychange"));
    expect(
      await dialog.findByText("你没有管理企业用户组的权限。"),
    ).toBeVisible();
    expect(dialog.getByRole("button", { name: "确认授权" })).toBeDisabled();
    expect(api.grantGroup).not.toHaveBeenCalled();
  });

  it("invalidates a group revocation when its version changes before confirmation", async () => {
    const user = userEvent.setup();
    api.groupGrants.mockResolvedValue({ items: [grant], can_manage: true });
    renderPanel(true, true);
    await screen.findByText("李主管");
    await user.click(screen.getByRole("tab", { name: "用户组授权" }));
    await user.click(
      await screen.findByRole("button", { name: "撤销用户组授权：产品团队" }),
    );
    const dialog = within(
      await screen.findByRole("dialog", { name: "撤销用户组授权" }),
    );
    api.groupGrants.mockResolvedValue({
      items: [{ ...grant, state_version: "group-grant-v2", member_count: 3 }],
      can_manage: true,
    });
    fireEvent(document, new Event("visibilitychange"));
    await waitFor(() =>
      expect(
        dialog.getByText("用户组或授权状态已变化，请重新选择。"),
      ).toBeVisible(),
    );
    expect(dialog.getByRole("button", { name: "确认撤销" })).toBeDisabled();
    expect(api.revokeGroup).not.toHaveBeenCalled();
  });

  it("refreshes effective membership when the final group source is lost", async () => {
    const inherited = {
      ...member,
      direct_grant: false,
      source_groups: [{ id: group.id, name: group.name }],
      effective_role: "member",
      status: "active",
      paused: false,
      can_restore: false,
    };
    api.members.mockResolvedValue([manager, inherited]);
    renderPanel();
    expect(
      await screen.findByRole("button", { name: "编辑成员权限：张三" }),
    ).toBeEnabled();
    expect(screen.getByText(group.name)).toBeVisible();
    api.members.mockResolvedValue([
      manager,
      {
        ...inherited,
        enabled: false,
        source_groups: [],
        effective_role: null,
        status: "no_source",
        can_delete: true,
        state_version: "member-v2",
      },
    ]);
    fireEvent(document, new Event("visibilitychange"));
    expect(
      await screen.findByRole("button", { name: "恢复成员：张三" }),
    ).toBeDisabled();
    expect(screen.queryByText(group.name)).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "删除成员记录：张三" }),
    ).toBeEnabled();
    expect(api.member).not.toHaveBeenCalled();
  });

  it("shows readable group members and revokes a versioned grant only after confirmation", async () => {
    const user = userEvent.setup();
    api.groupGrants.mockResolvedValue({ items: [grant], can_manage: true });
    renderPanel(true, true);
    await screen.findByText("李主管");
    await user.click(screen.getByRole("tab", { name: "用户组授权" }));
    await user.click(
      await screen.findByRole("button", { name: "查看组成员：产品团队" }),
    );
    const drawerElement = screen.getByRole("dialog", { name: "产品团队" });
    const drawer = within(drawerElement);
    expect(await drawer.findByText("张三")).toBeVisible();
    expect(drawer.queryByText(member.user_id)).not.toBeInTheDocument();
    await user.click(drawer.getByRole("button", { name: /close/i }));
    await waitFor(() => expect(drawerElement).not.toBeInTheDocument());
    await user.click(
      screen.getByRole("button", { name: "撤销用户组授权：产品团队" }),
    );
    const dialog = within(await screen.findByRole("dialog"));
    await waitFor(() =>
      expect(dialog.getByText("撤销用户组授权")).toBeVisible(),
    );
    expect(
      dialog.getByText(/个人授权和其他用户组授权仍保留/),
    ).toBeInTheDocument();
    expect(api.revokeGroup).not.toHaveBeenCalled();
    api.groupGrants.mockResolvedValue({ items: [], can_manage: true });
    await user.click(dialog.getByRole("button", { name: "确认撤销" }));
    expect(api.revokeGroup).toHaveBeenCalledWith(group.id, grant.state_version);
    expect(await screen.findByText("暂无用户组授权")).toBeVisible();
  });

  it("requires an explicit personal grant to promote a group-only member", async () => {
    const user = userEvent.setup();
    api.members.mockResolvedValue([
      manager,
      {
        ...member,
        direct_grant: false,
        source_groups: [{ id: group.id, name: group.name }],
        effective_role: "member",
        status: "active",
        paused: false,
      },
    ]);
    renderPanel();
    await user.click(
      await screen.findByRole("button", { name: "编辑成员权限：张三" }),
    );
    const dialog = within(screen.getByRole("dialog", { name: "编辑成员权限" }));
    expect(
      dialog.getByText(/授予企业知识管理员角色会新增个人授权/),
    ).toBeInTheDocument();
    expect(dialog.getByRole("button", { name: "确认保存" })).toBeDisabled();
    await chooseRole(dialog, "企业知识管理员");
    await user.click(dialog.getByRole("button", { name: "确认保存" }));
    expect(api.member).toHaveBeenCalledWith(member.user_id, "manager", {
      mode: "edit",
      expected_version: member.state_version,
    });
  });

  it("can explicitly add a direct grant for a member who lost their last group source", async () => {
    const user = userEvent.setup();
    api.members.mockResolvedValue([
      manager,
      {
        ...member,
        direct_grant: false,
        source_groups: [],
        effective_role: null,
        status: "no_source",
        paused: false,
        enabled: false,
        can_restore: false,
      },
    ]);
    api.candidates.mockResolvedValue([member]);
    renderPanel();
    expect(
      await screen.findByRole("button", { name: "恢复成员：张三" }),
    ).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "新增成员" }));
    const dialog = within(screen.getByRole("dialog", { name: "新增成员" }));
    await user.type(dialog.getByRole("combobox", { name: "选择用户" }), "张三");
    await user.click(await screen.findByText("张三 (zhangsan)"));
    expect(
      dialog.getByText(
        "保存后将新增个人授权，退出用户组不会撤销这份个人授权。",
      ),
    ).toBeInTheDocument();
    await user.click(dialog.getByRole("button", { name: "确认保存" }));
    expect(api.member).toHaveBeenCalledWith(member.user_id, "member", {
      mode: "add",
      expected_version: member.state_version,
    });
  });

  it("does not treat an inactive platform account as a removed enterprise membership", async () => {
    api.members.mockResolvedValue([
      manager,
      {
        ...member,
        enabled: false,
        direct_grant: true,
        status: "inactive_account",
        paused: false,
        can_restore: false,
        can_delete: false,
      },
    ]);
    renderPanel();
    expect(await screen.findByText("账号已停用")).toBeVisible();
    expect(
      screen.getByRole("button", { name: "恢复成员：张三" }),
    ).toBeDisabled();
    expect(
      screen.queryByRole("button", { name: "删除成员记录：张三" }),
    ).not.toBeInTheDocument();
    expect(api.deleteMember).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "移除成员：张三" }));
    const dialog = within(screen.getByRole("dialog", { name: "移除成员" }));
    api.members.mockResolvedValue([
      manager,
      {
        ...member,
        enabled: false,
        direct_grant: true,
        status: "inactive_account",
        paused: true,
        can_restore: false,
        can_delete: true,
      },
    ]);
    fireEvent.click(dialog.getByRole("button", { name: "确认移除" }));
    await waitFor(() =>
      expect(api.removeMember).toHaveBeenCalledWith(member.user_id),
    );
    expect(
      await screen.findByRole("button", { name: "删除成员记录：张三" }),
    ).toBeEnabled();
    expect(
      screen.getByRole("button", { name: "恢复成员：张三" }),
    ).toBeDisabled();
  });
});
