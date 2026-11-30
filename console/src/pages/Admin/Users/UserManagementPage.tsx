import { Tabs } from "antd";
import { UserRound, UsersRound } from "lucide-react";
import { useSyncExternalStore } from "react";
import { useTranslation } from "react-i18next";
import { useLocation, useNavigate } from "react-router-dom";
import {
  getAccessSessionGeneration,
  subscribeAccessSessionGeneration,
} from "../../../api/authSession";
import { useAuthStore } from "../../../stores/authStore";
import UsersPage from ".";
import UserGroupsPanel from "./UserGroupsPanel";
import styles from "./UserManagementPage.module.less";

export default function UserManagementPage() {
  const { t } = useTranslation();
  const { pathname, search } = useLocation();
  const navigate = useNavigate();
  const isAdmin = useAuthStore(
    (state) => state.user?.platform_role === "admin",
  );
  const generation = useSyncExternalStore(
    subscribeAccessSessionGeneration,
    getAccessSessionGeneration,
    getAccessSessionGeneration,
  );
  const tab =
    !isAdmin ||
    pathname === "/user-groups" ||
    new URLSearchParams(search).get("tab") === "groups"
      ? "groups"
      : "users";

  return (
    <section
      className={styles.page}
      aria-label={t("nav.userManagement", "用户管理")}
    >
      <Tabs
        className={styles.tabs}
        activeKey={tab}
        onChange={(key) => {
          navigate(
            key === "users"
              ? "/admin/users"
              : isAdmin
              ? "/admin/users?tab=groups"
              : "/user-groups",
          );
        }}
        destroyOnHidden
        items={[
          ...(isAdmin
            ? [
                {
                  key: "users",
                  label: (
                    <span className={styles.tabLabel}>
                      <UserRound size={17} />
                      {t("adminUsers.userTab", "用户")}
                    </span>
                  ),
                  children: <UsersPage key={generation} />,
                },
              ]
            : []),
          {
            key: "groups",
            label: (
              <span className={styles.tabLabel}>
                <UsersRound size={17} />
                {t("adminUsers.groupTab", "用户组")}
              </span>
            ),
            children: <UserGroupsPanel key={generation} />,
          },
        ]}
      />
    </section>
  );
}
