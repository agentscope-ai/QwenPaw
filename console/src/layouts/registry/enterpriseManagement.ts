import type { MenuItem } from "../../plugins/registry/types";

type MenuTreeItem = MenuItem & { __children?: MenuItem[] };

/** Enterprise governance is independent of platform and Agent permissions. */
export function filterEnterpriseManagementMenu(
  items: MenuItem[],
  allowed: boolean,
): MenuItem[] {
  if (allowed) return items;
  return items.flatMap((item) => {
    if (item.id === "core.enterprise-management") return [];
    const tree = item as MenuTreeItem;
    if (!tree.__children) return [item];
    const children = filterEnterpriseManagementMenu(tree.__children, false);
    if (!children.length && tree.isGroup) return [];
    return [{ ...tree, __children: children }];
  });
}
