import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "antd";
import i18n from "../../../i18n";
import { adminUsersApi, type AdminUser } from "../../../api/modules/adminUsers";
import UsersPage from ".";
import { useAuthStore } from "../../../stores/authStore";

vi.mock("../../../stores/authStore", async () => {
  const { create } = await import("zustand");
  return { useAuthStore: create(() => ({ user: { platform_role: "admin" } })) };
});

vi.mock("../../../api/modules/adminUsers", () => ({
  adminUsersApi: {
    list: vi.fn(),
    create: vi.fn(),
    setStatus: vi.fn(),
    setRole: vi.fn(),
    revokeSessions: vi.fn(),
    updateProfile: vi.fn(),
    resetPassword: vi.fn(),
    unlock: vi.fn(),
  },
}));

const users: AdminUser[] = [
  {
    id: "admin-id",
    username: "admin",
    platform_role: "admin" as const,
    status: "active" as const,
  },
  {
    id: "member-id",
    username: "member",
    display_name: "团队成员",
    platform_role: "member" as const,
    status: "active" as const,
  },
];

describe("UsersPage", () => {
  beforeEach(async () => {
    await i18n.changeLanguage("en");
    useAuthStore.setState({ user: { platform_role: "admin" } as never });
    vi.clearAllMocks();
    vi.mocked(adminUsersApi.list).mockResolvedValue(users);
    vi.mocked(adminUsersApi.create).mockResolvedValue({
      id: "new-id",
      username: "new-member",
      platform_role: "member",
      status: "active",
    });
  });

  it("shows platform users and their roles", async () => {
    render(
      <App>
        <UsersPage />
      </App>,
    );

    expect(await screen.findByText("admin")).toBeInTheDocument();
    expect(screen.getByText("member")).toBeInTheDocument();
    expect(screen.getByText("团队成员")).toBeInTheDocument();
    expect(screen.getByText("User Management")).toBeInTheDocument();
  });

  it("creates a member from the visible user form", async () => {
    render(
      <App>
        <UsersPage />
      </App>,
    );
    await screen.findByText("admin");

    fireEvent.click(screen.getByRole("button", { name: /Create User/ }));
    fireEvent.change(screen.getByLabelText("Username"), {
      target: { value: "new-member" },
    });
    fireEvent.change(screen.getByLabelText("Initial Password"), {
      target: { value: "member-password" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create" }));
    expect(
      await screen.findByText("Enter a nickname; spaces alone are not allowed"),
    ).toBeInTheDocument();
    expect(adminUsersApi.create).not.toHaveBeenCalled();
    fireEvent.change(screen.getByPlaceholderText(/例如：张三|e.g. Alex/), {
      target: { value: "   " },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create" }));
    await waitFor(() =>
      expect(screen.getByLabelText("Nickname")).toHaveAttribute(
        "aria-invalid",
        "true",
      ),
    );
    expect(adminUsersApi.create).not.toHaveBeenCalled();
    fireEvent.change(screen.getByPlaceholderText(/例如：张三|e.g. Alex/), {
      target: { value: " 新成员 " },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create" }));

    await waitFor(() =>
      expect(adminUsersApi.create).toHaveBeenCalledWith({
        username: "new-member",
        password: "member-password",
        display_name: "新成员",
        platform_role: "member",
      }),
    );
  });

  it("lets an administrator edit profile details and reset a password", async () => {
    render(
      <App>
        <UsersPage />
      </App>,
    );
    await screen.findByText("admin");

    expect(
      screen.getAllByRole("button", { name: "Edit Profile" }),
    ).toHaveLength(2);
    expect(
      screen.getAllByRole("button", { name: "Reset Password" }),
    ).toHaveLength(2);
  });

  it("requires a nickname when editing a legacy account and trims the saved name", async () => {
    render(
      <App>
        <UsersPage />
      </App>,
    );
    await screen.findByText("admin");
    fireEvent.click(screen.getAllByRole("button", { name: "Edit Profile" })[0]);
    fireEvent.submit(screen.getByLabelText("Nickname").closest("form")!);
    expect(
      await screen.findByText("Enter a nickname; spaces alone are not allowed"),
    ).toBeInTheDocument();
    expect(adminUsersApi.updateProfile).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText("Nickname"), {
      target: { value: " 管理员 " },
    });
    fireEvent.submit(screen.getByLabelText("Nickname").closest("form")!);
    await waitFor(() =>
      expect(adminUsersApi.updateProfile).toHaveBeenCalledWith(
        "admin-id",
        expect.objectContaining({ display_name: "管理员" }),
      ),
    );
  });

  it("lets an administrator unlock a temporarily locked user with Chinese confirmation", async () => {
    await i18n.changeLanguage("zh");
    vi.mocked(adminUsersApi.list).mockResolvedValueOnce([
      {
        ...users[1],
        login_locked: true,
        login_retry_after_seconds: 900,
        login_failed_attempts: 5,
      },
    ]);
    vi.mocked(adminUsersApi.unlock).mockResolvedValue({
      ...users[1],
      login_locked: false,
    });
    render(
      <App>
        <UsersPage />
      </App>,
    );
    await screen.findByText("member");
    expect(screen.getByText(/暂时锁定，剩余/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "解锁登录" }));
    expect((await screen.findAllByText("解除登录锁定"))[0]).toBeInTheDocument();
    const buttons = screen.getAllByRole("button", { name: "解锁登录" });
    const confirm = buttons[buttons.length - 1];
    fireEvent.click(confirm);
    await waitFor(() =>
      expect(adminUsersApi.unlock).toHaveBeenCalledWith("member-id"),
    );
    expect(
      await screen.findByText("登录锁定及失败次数已清除"),
    ).toBeInTheDocument();
  });

  it("does not expose user-management requests or unlock controls to a member", async () => {
    await i18n.changeLanguage("zh");
    useAuthStore.setState({ user: { platform_role: "member" } as never });
    render(
      <App>
        <UsersPage />
      </App>,
    );
    expect(screen.getByText("仅管理员可以管理用户")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "解锁登录" })).toBeNull();
    expect(adminUsersApi.list).not.toHaveBeenCalled();
    expect(adminUsersApi.unlock).not.toHaveBeenCalled();
  });

  it("keeps unlocking disabled for a disabled account", async () => {
    await i18n.changeLanguage("zh");
    vi.mocked(adminUsersApi.list).mockResolvedValueOnce([
      {
        ...users[1],
        status: "disabled",
        login_locked: true,
        login_retry_after_seconds: 900,
        login_failed_attempts: 5,
      },
    ]);
    render(
      <App>
        <UsersPage />
      </App>,
    );
    await screen.findByText("member");
    expect(screen.getByRole("button", { name: "解锁登录" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "解锁登录" }));
    expect(adminUsersApi.unlock).not.toHaveBeenCalled();
  });

  it("searches nicknames and combines role and status filters without changing accounts", async () => {
    await i18n.changeLanguage("zh");
    vi.mocked(adminUsersApi.list).mockResolvedValue([
      ...users,
      {
        ...users[1],
        id: "inactive-id",
        username: "archived",
        display_name: "离职成员",
        status: "disabled",
      },
    ]);
    render(
      <App>
        <UsersPage />
      </App>,
    );
    await screen.findByText("archived");

    fireEvent.change(screen.getByRole("textbox", { name: "搜索用户" }), {
      target: { value: " 团队 " },
    });
    expect(screen.getByText("member")).toBeInTheDocument();
    expect(screen.queryByText("admin")).not.toBeInTheDocument();
    expect(screen.queryByText("archived")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "清除筛选" }));
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "筛选角色" }));
    fireEvent.click(screen.getAllByText("普通用户").slice(-1)[0]);
    expect(
      within(screen.getByRole("table")).queryByText("admin"),
    ).not.toBeInTheDocument();
    expect(
      within(screen.getByRole("table")).getByText("member"),
    ).toBeInTheDocument();

    fireEvent.mouseDown(screen.getByRole("combobox", { name: "筛选状态" }));
    fireEvent.click(
      screen.getAllByText(i18n.t("adminUsers.disabled")).slice(-1)[0],
    );
    expect(screen.getByText("archived")).toBeInTheDocument();
    expect(
      within(screen.getByRole("table")).queryByText("member"),
    ).not.toBeInTheDocument();
    expect(screen.getByText("显示 1 / 3 位用户")).toBeInTheDocument();
    expect(adminUsersApi.setRole).not.toHaveBeenCalled();
    expect(adminUsersApi.setStatus).not.toHaveBeenCalled();
  });

  it("confirms role changes and disables the affected row while saving", async () => {
    await i18n.changeLanguage("zh");
    let resolveRole!: (user: AdminUser) => void;
    vi.mocked(adminUsersApi.setRole).mockImplementation(
      () =>
        new Promise<AdminUser>((resolve) => {
          resolveRole = resolve;
        }),
    );
    render(
      <App>
        <UsersPage />
      </App>,
    );
    await screen.findByText("团队成员");

    const changeMemberRole = () => {
      fireEvent.mouseDown(
        screen.getByRole("combobox", { name: "团队成员（member） 角色" }),
      );
      fireEvent.click(screen.getAllByText("管理员").slice(-1)[0]);
    };
    changeMemberRole();
    expect(await screen.findByRole("dialog")).toHaveTextContent(
      "确认更改用户角色",
    );
    expect(adminUsersApi.setRole).not.toHaveBeenCalled();
    fireEvent.click(
      within(await screen.findByRole("dialog")).getByRole("button", {
        name: /确\s*认/,
      }),
    );
    await waitFor(() =>
      expect(adminUsersApi.setRole).toHaveBeenCalledWith("member-id", "admin"),
    );
    expect(
      screen.getByRole("combobox", { name: "团队成员（member） 角色" }),
    ).toBeDisabled();
    const row = within(screen.getByRole("table"))
      .getByText("member")
      .closest("tr")!;
    expect(
      within(row).getByRole("button", { name: "编辑资料" }),
    ).toBeDisabled();

    vi.mocked(adminUsersApi.list).mockResolvedValue([
      users[0],
      { ...users[1], platform_role: "admin" },
    ]);
    resolveRole({ ...users[1], platform_role: "admin" });
    await waitFor(() =>
      expect(
        screen.getByRole("combobox", { name: "团队成员（member） 角色" }),
      ).not.toBeDisabled(),
    );
    expect(within(row).getByText("管理员")).toBeInTheDocument();
  });

  it("leaves the role unchanged when the confirmation is cancelled", async () => {
    await i18n.changeLanguage("zh");
    render(
      <App>
        <UsersPage />
      </App>,
    );
    await screen.findByText("团队成员");
    fireEvent.mouseDown(
      screen.getByRole("combobox", { name: "团队成员（member） 角色" }),
    );
    fireEvent.click(screen.getAllByText("管理员").slice(-1)[0]);
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: /取\s*消/ }));
    expect(adminUsersApi.setRole).not.toHaveBeenCalled();
    const row = within(screen.getByRole("table"))
      .getByText("member")
      .closest("tr")!;
    expect(within(row).getByText("普通用户")).toBeInTheDocument();
    expect(within(row).getByRole("combobox")).not.toBeDisabled();
  });

  it("preserves the role and keeps the confirmation open when the backend rejects it", async () => {
    await i18n.changeLanguage("zh");
    vi.mocked(adminUsersApi.setRole).mockRejectedValueOnce(
      new Error("last_active_admin"),
    );
    render(
      <App>
        <UsersPage />
      </App>,
    );
    await screen.findByText("admin");
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "admin 角色" }));
    fireEvent.click(screen.getAllByText("普通用户").slice(-1)[0]);
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: /确\s*认/ }));
    await waitFor(() =>
      expect(adminUsersApi.setRole).toHaveBeenCalledWith("admin-id", "member"),
    );
    await waitFor(() =>
      expect(
        screen.getByRole("combobox", { name: "admin 角色" }),
      ).not.toBeDisabled(),
    );
    expect(
      within(
        within(screen.getByRole("table")).getByText("admin").closest("tr")!,
      ).getByText("管理员"),
    ).toBeInTheDocument();
    expect(dialog).toBeInTheDocument();
  });
});
