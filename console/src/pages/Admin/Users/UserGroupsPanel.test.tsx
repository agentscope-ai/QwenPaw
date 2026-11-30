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
import { clearAccessSession } from "../../../api/authSession";
import { ApiRequestError } from "../../../api/request";
import i18n from "../../../i18n";
import UserGroupsPanel from "./UserGroupsPanel";

const api = vi.hoisted(() => ({
  groups: vi.fn(),
  group: vi.fn(),
  createGroup: vi.fn(),
  updateGroup: vi.fn(),
  deleteGroup: vi.fn(),
  groupMembers: vi.fn(),
  setGroupMember: vi.fn(),
  groupCandidates: vi.fn(),
}));
vi.mock("../../../api/modules/knowledge", () => ({
  knowledgeSpacesApi: api,
}));

const group = {
  id: "aaaaaaaa-1111-1111-1111-111111111111",
  name: "产品团队",
  created_by: "creator-id",
  created_by_display_name: "李主管",
  member_count: 1,
  created_at: "2026-11-01T10:00:00Z",
  updated_at: "2026-11-02T10:00:00Z",
};
const member = {
  user_id: "bbbbbbbb-2222-2222-2222-222222222222",
  display_name: "李四",
};
const candidate = {
  user_id: "cccccccc-3333-3333-3333-333333333333",
  username: "zhangsan",
  display_name: "张三",
};
const snapshot = { items: [group], can_manage: true, can_delete: true };

function renderPanel() {
  return render(
    <ConfigProvider theme={{ token: { motion: false } }}>
      <App>
        <UserGroupsPanel />
      </App>
    </ConfigProvider>,
  );
}

async function openDetail(user: ReturnType<typeof userEvent.setup>) {
  await user.click(
    await screen.findByRole("button", { name: "查看详情与成员：产品团队" }),
  );
  return await screen.findByRole("region", { name: "用户组成员" });
}

describe("UserGroupsPanel", () => {
  beforeEach(async () => {
    await i18n.changeLanguage("zh");
    Object.values(api).forEach((mock) => mock.mockReset());
    api.groups.mockResolvedValue(snapshot);
    api.group.mockResolvedValue(group);
    api.groupMembers.mockResolvedValue({ items: [member] });
    api.createGroup.mockResolvedValue(group);
    api.updateGroup.mockResolvedValue(group);
    api.deleteGroup.mockResolvedValue(undefined);
    api.setGroupMember.mockResolvedValue(undefined);
    api.groupCandidates.mockResolvedValue([candidate]);
  });

  it("uses knowledge management capability and hides all groups and member actions without it", async () => {
    api.groups.mockResolvedValue({ ...snapshot, can_manage: false });
    renderPanel();
    expect(await screen.findByText("你没有用户组管理权限。")).toBeVisible();
    expect(screen.queryByText("产品团队")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "创建用户组" }),
    ).not.toBeInTheDocument();
    expect(api.groupMembers).not.toHaveBeenCalled();
    expect(api.groupCandidates).not.toHaveBeenCalled();
  });

  it("shows group metadata, filters locally and refreshes without a request loop", async () => {
    const user = userEvent.setup();
    renderPanel();
    expect(await screen.findByText("李主管")).toBeVisible();
    expect(screen.queryByText("creator-id")).not.toBeInTheDocument();
    const search = screen.getByRole("textbox", { name: "搜索用户组或创建人" });
    await user.type(search, "不存在");
    expect(screen.getByText("没有匹配的用户组")).toBeVisible();
    await user.clear(search);
    await user.type(search, "李主管");
    expect(
      screen.getByRole("button", { name: "查看用户组：产品团队" }),
    ).toBeVisible();
    expect(api.groups).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole("button", { name: /刷新/ }));
    await waitFor(() => expect(api.groups).toHaveBeenCalledTimes(2));
  });

  it("keeps deletion disabled when the database capability is not installed", async () => {
    api.groups.mockResolvedValue({ ...snapshot, can_delete: false });
    renderPanel();
    expect(
      await screen.findByRole("button", { name: "删除用户组：产品团队" }),
    ).toBeDisabled();
    expect(
      screen.getByText("完成数据库升级后可删除用户组，请联系管理员完成更新。"),
    ).toBeVisible();
    expect(
      screen.getByRole("button", { name: "重命名用户组：产品团队" }),
    ).toBeEnabled();
    expect(api.deleteGroup).not.toHaveBeenCalled();
  });

  it("validates and trims new names then opens the saved group", async () => {
    const user = userEvent.setup();
    renderPanel();
    await user.click(await screen.findByRole("button", { name: "创建用户组" }));
    const dialog = within(screen.getByRole("dialog", { name: "创建用户组" }));
    await user.click(dialog.getByRole("button", { name: /保\s*存/ }));
    expect(
      await dialog.findByText("请输入用户组名称，不能只包含空格。"),
    ).toBeVisible();
    expect(api.createGroup).not.toHaveBeenCalled();
    await user.type(dialog.getByLabelText("用户组名称"), "  产品团队  ");
    await user.click(dialog.getByRole("button", { name: /保\s*存/ }));
    await waitFor(() =>
      expect(api.createGroup).toHaveBeenCalledWith("产品团队"),
    );
    expect(
      await screen.findByRole("region", { name: "用户组成员" }),
    ).toBeVisible();
    expect(api.groups).toHaveBeenCalledTimes(2);
  });

  it("prevents repeat rename submissions and keeps failed edits reviewable", async () => {
    const user = userEvent.setup();
    let reject!: (error: unknown) => void;
    api.updateGroup.mockImplementation(
      () =>
        new Promise((_resolve, rejectPromise) => {
          reject = rejectPromise;
        }),
    );
    renderPanel();
    await user.click(
      await screen.findByRole("button", { name: "重命名用户组：产品团队" }),
    );
    const dialog = within(screen.getByRole("dialog", { name: "重命名用户组" }));
    const name = dialog.getByLabelText("用户组名称");
    await user.clear(name);
    await user.type(name, "交付团队");
    await user.dblClick(dialog.getByRole("button", { name: /保\s*存/ }));
    expect(api.updateGroup).toHaveBeenCalledTimes(1);
    expect(api.updateGroup).toHaveBeenCalledWith(group.id, "交付团队");
    await act(async () =>
      reject(new ApiRequestError("没有管理该用户组的权限。", 403)),
    );
    expect(await dialog.findByText("没有管理该用户组的权限。")).toBeVisible();
    expect(name).toHaveValue("交付团队");
  });

  it("requires explicit confirmation before deleting a group and refreshes after success", async () => {
    const user = userEvent.setup();
    renderPanel();
    await user.click(
      await screen.findByRole("button", { name: "删除用户组：产品团队" }),
    );
    const dialog = within(screen.getByRole("dialog", { name: "删除用户组" }));
    await waitFor(() =>
      expect(dialog.getByText(/用户账号和知识文件不会被删除/)).toBeVisible(),
    );
    expect(api.deleteGroup).not.toHaveBeenCalled();
    api.groups.mockResolvedValue({ ...snapshot, items: [] });
    await user.click(dialog.getByRole("button", { name: "确认删除" }));
    expect(api.deleteGroup).toHaveBeenCalledWith(group.id);
    expect(
      await screen.findByText("暂无用户组，创建一个团队分组开始管理成员。"),
    ).toBeVisible();
  });

  it("uses nickname search to add members and confirms member removal", async () => {
    const user = userEvent.setup();
    renderPanel();
    const region = await openDetail(user);
    const details = within(region);
    expect(details.getByText("李四")).toBeVisible();
    expect(
      screen.queryByText(/不改变平台角色或智能体权限/),
    ).not.toBeInTheDocument();
    const picker = details.getByRole("combobox", { name: "选择用户" });
    await user.type(picker, "张三");
    await user.click(await screen.findByText("张三 (zhangsan)"));
    expect(api.groupCandidates).toHaveBeenCalledWith(
      group.id,
      "张三",
      expect.any(AbortSignal),
    );
    api.groupMembers.mockResolvedValue({
      items: [
        member,
        { user_id: candidate.user_id, display_name: candidate.display_name },
      ],
    });
    await user.click(details.getByRole("button", { name: "添加成员" }));
    await waitFor(() =>
      expect(api.setGroupMember).toHaveBeenCalledWith(
        group.id,
        candidate.user_id,
        true,
      ),
    );
    expect(await details.findByText("张三")).toBeVisible();
    await user.type(
      details.getByRole("textbox", { name: "搜索组内成员" }),
      "张三",
    );
    expect(details.queryByText("李四")).not.toBeInTheDocument();
    await user.clear(details.getByRole("textbox", { name: "搜索组内成员" }));
    const removeButton = details.getByRole("button", {
      name: "移出用户组：李四",
    });
    await waitFor(() => expect(removeButton).toBeEnabled());
    await user.click(removeButton);
    const confirmationText = await screen.findByText("即将移出成员：");
    const confirmation = within(
      confirmationText.closest('[role="dialog"]') as HTMLElement,
    );
    expect(api.setGroupMember).toHaveBeenCalledTimes(1);
    api.groupMembers.mockResolvedValue({
      items: [
        { user_id: candidate.user_id, display_name: candidate.display_name },
      ],
    });
    await user.click(confirmation.getByRole("button", { name: "确认移出" }));
    await waitFor(() =>
      expect(api.setGroupMember).toHaveBeenCalledWith(
        group.id,
        member.user_id,
        false,
      ),
    );
    await waitFor(() =>
      expect(details.queryByText("李四")).not.toBeInTheDocument(),
    );
  });

  it("rechecks permissions on browser visibility and closes privileged details", async () => {
    const user = userEvent.setup();
    renderPanel();
    await openDetail(user);
    api.groups.mockResolvedValue({ ...snapshot, can_manage: false });
    fireEvent(document, new Event("visibilitychange"));
    expect(await screen.findByText("你没有用户组管理权限。")).toBeVisible();
    expect(
      screen.queryByRole("region", { name: "用户组成员" }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("combobox", { name: "选择用户" }),
    ).not.toBeInTheDocument();
  });

  it("keeps a backend rejection visible when group permissions change after a candidate is selected", async () => {
    const user = userEvent.setup();
    api.setGroupMember.mockRejectedValue(
      new ApiRequestError("不能通过加入用户组扩大自己的知识权限。", 403),
    );
    renderPanel();
    const members = within(await openDetail(user));
    await user.type(
      members.getByRole("combobox", { name: "选择用户" }),
      "张三",
    );
    await user.click(await screen.findByText("张三 (zhangsan)"));
    await user.click(members.getByRole("button", { name: "添加成员" }));
    expect(
      await members.findByText("不能通过加入用户组扩大自己的知识权限。"),
    ).toBeVisible();
    expect(api.setGroupMember).toHaveBeenCalledWith(
      group.id,
      candidate.user_id,
      true,
    );
    expect(members.getByText("李四")).toBeVisible();
    expect(
      members.queryByRole("button", { name: "移出用户组：张三" }),
    ).not.toBeInTheDocument();
    expect(api.groupMembers).toHaveBeenCalledTimes(1);
  });

  it("does not inject users excluded by the group's authorized candidate endpoint", async () => {
    const user = userEvent.setup();
    api.groupCandidates.mockResolvedValue([]);
    renderPanel();
    const members = within(await openDetail(user));
    await user.type(
      members.getByRole("combobox", { name: "选择用户" }),
      "张三",
    );
    await waitFor(() =>
      expect(api.groupCandidates).toHaveBeenCalledWith(
        group.id,
        "张三",
        expect.any(AbortSignal),
      ),
    );
    expect(screen.queryByText("张三 (zhangsan)")).not.toBeInTheDocument();
    expect(members.getByRole("button", { name: "添加成员" })).toBeDisabled();
    expect(api.setGroupMember).not.toHaveBeenCalled();
  });

  it("ignores a pending old identity request after the authenticated session changes", async () => {
    let finish!: (value: typeof snapshot) => void;
    api.groups.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    api.groups.mockResolvedValue({
      ...snapshot,
      items: [{ ...group, name: "新身份团队" }],
    });
    renderPanel();
    await waitFor(() => expect(api.groups).toHaveBeenCalledTimes(1));
    const signal = api.groups.mock.calls[0][0] as AbortSignal;
    act(() => clearAccessSession(false));
    expect(
      await screen.findByRole("button", { name: "查看用户组：新身份团队" }),
    ).toBeVisible();
    expect(signal.aborted).toBe(true);
    await act(async () => finish(snapshot));
    expect(
      screen.queryByRole("button", { name: "查看用户组：产品团队" }),
    ).not.toBeInTheDocument();
  });

  it("discards an old identity mutation response without opening its group", async () => {
    const user = userEvent.setup();
    let finish!: (value: typeof group) => void;
    api.createGroup.mockImplementation(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    renderPanel();
    await user.click(await screen.findByRole("button", { name: "创建用户组" }));
    const dialog = within(screen.getByRole("dialog", { name: "创建用户组" }));
    await user.type(dialog.getByLabelText("用户组名称"), "旧身份团队");
    await user.click(dialog.getByRole("button", { name: /保\s*存/ }));
    await waitFor(() => expect(api.createGroup).toHaveBeenCalledTimes(1));
    api.groups.mockResolvedValue({ ...snapshot, can_manage: false });
    act(() => clearAccessSession(false));
    expect(await screen.findByText("你没有用户组管理权限。")).toBeVisible();
    await act(async () => finish(group));
    expect(api.group).not.toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});
