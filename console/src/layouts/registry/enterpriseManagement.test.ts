import { expect, it } from "vitest";
import type { MenuItem } from "../../plugins/registry/types";
import { filterEnterpriseManagementMenu } from "./enterpriseManagement";
import { BUILTIN_MENU } from "./builtinMenu";

it("places enterprise management after user management without a platform capability", () => {
  const item = BUILTIN_MENU.find(
    (entry) => entry.id === "core.enterprise-management",
  );
  expect(item).toMatchObject({
    location: "primary.settings",
    parentId: "core.settings-group",
    route: "core.enterprise-management",
    order: 121,
  });
  expect(item?.capability).toBeUndefined();
  expect(item?.icon).toBeDefined();
});

it("filters nested enterprise entries and empty groups without hiding unrelated menus", () => {
  const enterprise = { id: "core.enterprise-management", label: "企业管理" };
  const users = { id: "core.admin-users", label: "用户管理" };
  const items: (MenuItem & { __children: MenuItem[] })[] = [
    {
      id: "settings",
      label: "设置",
      isGroup: true,
      __children: [users, enterprise],
    },
    {
      id: "empty",
      label: "空分组",
      isGroup: true,
      __children: [enterprise],
    },
  ];
  expect(filterEnterpriseManagementMenu(items, true)).toBe(items);
  expect(filterEnterpriseManagementMenu(items, false)).toEqual([
    { ...items[0], __children: [users] },
  ]);
});
