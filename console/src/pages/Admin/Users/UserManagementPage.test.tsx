import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import i18n from "../../../i18n";
import { useAuthStore } from "../../../stores/authStore";
import UserManagementPage from "./UserManagementPage";

vi.mock(".", () => ({ default: () => <div>用户列表内容</div> }));
vi.mock("./UserGroupsPanel", () => ({
  default: () => <div>用户组列表内容</div>,
}));

beforeEach(async () => {
  await i18n.changeLanguage("zh");
  useAuthStore.setState({
    user: { id: "admin", platform_role: "admin" } as never,
  });
});

function Location() {
  const { pathname, search } = useLocation();
  return (
    <output>
      {pathname}
      {search}
    </output>
  );
}

function show(path = "/admin/users") {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <UserManagementPage />
      <Location />
    </MemoryRouter>,
  );
}

it("separates user and group management and preserves the chosen tab in the URL", () => {
  show();
  expect(screen.getByText("用户列表内容")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("tab", { name: "用户组" }));
  expect(screen.getByText("用户组列表内容")).toBeInTheDocument();
  expect(screen.getByText("/admin/users?tab=groups")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("tab", { name: "用户" }));
  expect(screen.getByText("/admin/users")).toBeInTheDocument();
});

it("opens a linked group tab directly without the old enterprise drawer", () => {
  show("/admin/users?tab=groups");
  expect(screen.getByRole("tab", { name: "用户组" })).toHaveAttribute(
    "aria-selected",
    "true",
  );
  expect(
    screen.queryByRole("button", { name: "企业设置" }),
  ).not.toBeInTheDocument();
});

it("never mounts platform user management for a non-admin group manager", () => {
  useAuthStore.setState({
    user: { id: "enterprise-manager", platform_role: "member" } as never,
  });
  show("/user-groups");
  expect(screen.getByText("用户组列表内容")).toBeInTheDocument();
  expect(screen.queryByRole("tab", { name: "用户" })).not.toBeInTheDocument();
  expect(screen.queryByText("用户列表内容")).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "企业设置" }),
  ).not.toBeInTheDocument();
});
