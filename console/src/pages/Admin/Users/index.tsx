import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  App,
  Avatar,
  Button,
  Card,
  Form,
  Input,
  Modal,
  Select,
  Space,
  Table,
  Tag,
  Tooltip,
  Typography,
} from "antd";
import {
  CheckCircleOutlined,
  ClearOutlined,
  EditOutlined,
  KeyOutlined,
  LockOutlined,
  LogoutOutlined,
  PlusOutlined,
  ReloadOutlined,
  SafetyCertificateOutlined,
  SearchOutlined,
  StopOutlined,
  UnlockOutlined,
  UserOutlined,
} from "@ant-design/icons";
import {
  adminUsersApi,
  type AdminUser,
  type AdminUserProfileInput,
  type CreateAdminUserRequest,
} from "../../../api/modules/adminUsers";
import { formatGovernanceError } from "./errors";
import { useAuthStore } from "../../../stores/authStore";
import { userDisplayName, userIdentityLabel } from "../../../utils/userDisplay";

import styles from "./index.module.less";

export default function UsersPage() {
  const { t } = useTranslation();
  const { message, modal } = App.useApp();
  const isAdmin = useAuthStore(
    (state) => state.user?.platform_role === "admin",
  );
  const [users, setUsers] = useState<AdminUser[]>([]);
  const [loading, setLoading] = useState(false);
  const [creating, setCreating] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const [editingUser, setEditingUser] = useState<AdminUser | null>(null);
  const [resettingUser, setResettingUser] = useState<AdminUser | null>(null);
  const [saving, setSaving] = useState(false);
  const [query, setQuery] = useState("");
  const [roleFilter, setRoleFilter] = useState<AdminUser["platform_role"]>();
  const [statusFilter, setStatusFilter] = useState<
    AdminUser["status"] | "locked"
  >();
  const [pendingUsers, setPendingUsers] = useState<Record<string, string>>({});
  const [loadedAt, setLoadedAt] = useState(Date.now);
  const [now, setNow] = useState(Date.now);
  const [form] = Form.useForm<CreateAdminUserRequest>();
  const [profileForm] = Form.useForm<AdminUserProfileInput>();
  const [passwordForm] = Form.useForm<{
    new_password: string;
    confirm_password: string;
  }>();

  const load = useCallback(async () => {
    if (!isAdmin) return;
    setLoading(true);
    try {
      setUsers(await adminUsersApi.list());
      setLoadedAt(Date.now());
      setNow(Date.now());
    } catch (error) {
      message.error(formatGovernanceError(error, t));
    } finally {
      setLoading(false);
    }
  }, [message, t, isAdmin]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (!users.some((user) => user.login_locked)) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [users]);

  const remainingSeconds = (user: AdminUser) =>
    Math.max(
      0,
      (user.login_retry_after_seconds ?? 0) -
        Math.floor((now - loadedAt) / 1000),
    );

  const isLoginLocked = (user: AdminUser) =>
    Boolean(user.login_locked && remainingSeconds(user) > 0);
  const setUserPending = (userId: string, action?: string) => {
    setPendingUsers((current) => {
      const next = { ...current };
      if (action) next[userId] = action;
      else delete next[userId];
      return next;
    });
  };
  const roleName = (role: AdminUser["platform_role"]) =>
    role === "admin"
      ? t("account.roleAdmin", "管理员")
      : t("account.roleMember", "普通用户");
  const roleOptions = (["member", "admin"] as const).map((role) => ({
    value: role,
    label: (
      <span className={styles.roleLabel}>
        {role === "admin" ? <SafetyCertificateOutlined /> : <UserOutlined />}
        {roleName(role)}
      </span>
    ),
  }));
  const filteredUsers = useMemo(() => {
    const normalizedQuery = query.trim().toLocaleLowerCase();
    return users.filter((user) => {
      const matchesQuery =
        !normalizedQuery ||
        [user.username, user.display_name].some(
          (value) => value?.toLocaleLowerCase().includes(normalizedQuery),
        );
      const locked = Boolean(
        user.login_locked &&
          (user.login_retry_after_seconds ?? 0) >
            Math.floor((now - loadedAt) / 1000),
      );
      return (
        matchesQuery &&
        (!roleFilter || user.platform_role === roleFilter) &&
        (!statusFilter ||
          (statusFilter === "locked" ? locked : user.status === statusFilter))
      );
    });
  }, [users, query, roleFilter, statusFilter, loadedAt, now]);
  const hasFilters = Boolean(query || roleFilter || statusFilter);

  const unlockUser = async (user: AdminUser) => {
    await modal.confirm({
      title: t("adminUsers.unlockTitle"),
      content: t("adminUsers.unlockConfirm", {
        username: userIdentityLabel(user),
      }),
      okText: t("adminUsers.unlock"),
      cancelText: t("common.cancel"),
      onOk: async () => {
        setUserPending(user.id, "unlock");
        try {
          await adminUsersApi.unlock(user.id);
          message.success(t("adminUsers.unlocked"));
          await load();
        } catch (error) {
          message.error(formatGovernanceError(error, t));
          throw error;
        } finally {
          setUserPending(user.id);
        }
      },
    });
  };

  const createUser = async (values: CreateAdminUserRequest) => {
    setCreating(true);
    try {
      await adminUsersApi.create({
        ...values,
        display_name: values.display_name.trim(),
      });
      message.success(t("adminUsers.created", "User created"));
      setCreateOpen(false);
      form.resetFields();
      await load();
    } catch (error) {
      message.error(formatGovernanceError(error, t));
    } finally {
      setCreating(false);
    }
  };

  const updateRole = async (
    user: AdminUser,
    platformRole: AdminUser["platform_role"],
  ) => {
    if (platformRole === user.platform_role || pendingUsers[user.id]) return;
    await modal.confirm({
      title: t("adminUsers.roleChangeTitle", "确认更改用户角色"),
      content: (
        <div className={styles.confirmContent}>
          <Typography.Text strong>{userIdentityLabel(user)}</Typography.Text>
          <Typography.Paragraph>
            {t(
              "adminUsers.roleChangeConfirm",
              "将角色由「{{from}}」更改为「{{to}}」。",
              {
                from: roleName(user.platform_role),
                to: roleName(platformRole),
              },
            )}
          </Typography.Paragraph>
          <Typography.Text type="secondary">
            {t(
              "adminUsers.roleChangeHint",
              "角色决定平台管理权限，请确认此变更符合用户的职责。",
            )}
          </Typography.Text>
        </div>
      ),
      okText: t("common.confirm", "确认"),
      cancelText: t("common.cancel", "取消"),
      okButtonProps: { danger: platformRole === "member" },
      onOk: async () => {
        setUserPending(user.id, "role");
        try {
          await adminUsersApi.setRole(user.id, platformRole);
          message.success(t("adminUsers.roleUpdated", "用户角色已更新"));
          await load();
        } catch (error) {
          message.error(formatGovernanceError(error, t));
          throw error;
        } finally {
          setUserPending(user.id);
        }
      },
    });
  };

  const toggleStatus = async (user: AdminUser) => {
    const nextStatus = user.status === "active" ? "disabled" : "active";
    await modal.confirm({
      title:
        nextStatus === "disabled"
          ? t("adminUsers.disableTitle", "Disable user")
          : t("adminUsers.enableTitle", "Enable user"),
      content: userIdentityLabel(user),
      okButtonProps: { danger: nextStatus === "disabled" },
      okText: t("common.confirm", "确认"),
      cancelText: t("common.cancel", "取消"),
      onOk: async () => {
        setUserPending(user.id, "status");
        try {
          await adminUsersApi.setStatus(user.id, nextStatus);
          await load();
        } catch (error) {
          message.error(formatGovernanceError(error, t));
          throw error;
        } finally {
          setUserPending(user.id);
        }
      },
    });
  };

  const revokeSessions = async (user: AdminUser) => {
    await modal.confirm({
      title: t("adminUsers.revokeTitle", "Revoke login sessions"),
      content: userIdentityLabel(user),
      okText: t("common.confirm", "确认"),
      cancelText: t("common.cancel", "取消"),
      onOk: async () => {
        setUserPending(user.id, "sessions");
        try {
          const result = await adminUsersApi.revokeSessions(user.id);
          message.success(
            t("adminUsers.revoked", "Revoked {{count}} sessions", {
              count: result.revoked_sessions,
            }),
          );
        } catch (error) {
          message.error(formatGovernanceError(error, t));
          throw error;
        } finally {
          setUserPending(user.id);
        }
      },
    });
  };

  const openProfile = (user: AdminUser) => {
    setEditingUser(user);
    profileForm.setFieldsValue({
      username: user.username,
      display_name: user.display_name ?? "",
      email: user.email ?? "",
      phone: user.phone ?? "",
      department: user.department ?? "",
      job_title: user.job_title ?? "",
      remark: user.remark ?? "",
    });
  };

  const saveProfile = async (values: AdminUserProfileInput) => {
    if (!editingUser) return;
    setSaving(true);
    try {
      await adminUsersApi.updateProfile(editingUser.id, {
        ...values,
        display_name: values.display_name?.trim(),
      });
      message.success(t("adminUsers.profileSaved", "User profile saved"));
      setEditingUser(null);
      await load();
    } catch (error) {
      message.error(formatGovernanceError(error, t));
    } finally {
      setSaving(false);
    }
  };

  const resetPassword = async (values: { new_password: string }) => {
    if (!resettingUser) return;
    setSaving(true);
    try {
      const result = await adminUsersApi.resetPassword(
        resettingUser.id,
        values.new_password,
      );
      message.success(
        t(
          "adminUsers.passwordResetDone",
          "Password reset; {{count}} sessions revoked",
          {
            count: result.revoked_sessions,
          },
        ),
      );
      setResettingUser(null);
      passwordForm.resetFields();
    } catch (error) {
      message.error(formatGovernanceError(error, t));
    } finally {
      setSaving(false);
    }
  };

  if (!isAdmin)
    return <Typography.Text>{t("adminUsers.adminOnly")}</Typography.Text>;

  return (
    <div className={styles.page}>
      <Card className={styles.userCard}>
        <div className={styles.header}>
          <div className={styles.heading}>
            <span className={styles.headingIcon}>
              <UserOutlined />
            </span>
            <div>
              <div className={styles.titleRow}>
                <Typography.Title level={3}>
                  {t("adminUsers.title", "用户管理")}
                </Typography.Title>
                <span className={styles.totalCount}>{users.length}</span>
              </div>
              <Typography.Text type="secondary">
                {t(
                  "adminUsers.description",
                  "创建用户、管理角色与账户状态，保障团队安全协作。",
                )}
              </Typography.Text>
            </div>
          </div>
          <Space className={styles.headerActions}>
            <Tooltip title={t("common.refresh", "刷新")}>
              <Button
                aria-label={t("common.refresh", "刷新")}
                icon={<ReloadOutlined />}
                loading={loading}
                onClick={() => void load()}
              />
            </Tooltip>
            <Button
              type="primary"
              icon={<PlusOutlined />}
              onClick={() => setCreateOpen(true)}
            >
              {t("adminUsers.create", "创建用户")}
            </Button>
          </Space>
        </div>

        <div className={styles.toolbar}>
          <Input
            className={styles.searchInput}
            prefix={<SearchOutlined />}
            aria-label={t("adminUsers.searchLabel", "搜索用户")}
            placeholder={t("adminUsers.searchPlaceholder", "搜索昵称或用户名")}
            allowClear
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
          <Select
            className={styles.filterSelect}
            aria-label={t("adminUsers.roleFilter", "筛选角色")}
            placeholder={t("adminUsers.allRoles", "全部角色")}
            allowClear
            value={roleFilter}
            onChange={setRoleFilter}
            options={roleOptions}
          />
          <Select
            className={styles.filterSelect}
            aria-label={t("adminUsers.statusFilter", "筛选状态")}
            placeholder={t("adminUsers.allStatuses", "全部状态")}
            allowClear
            value={statusFilter}
            onChange={setStatusFilter}
            options={[
              { value: "active", label: t("adminUsers.active", "启用") },
              { value: "disabled", label: t("adminUsers.disabled", "停用") },
              {
                value: "locked",
                label: t("adminUsers.lockedFilter", "登录锁定"),
              },
            ]}
          />
          {hasFilters && (
            <Button
              type="text"
              icon={<ClearOutlined />}
              aria-label={t("adminUsers.clearFilters", "清除筛选")}
              onClick={() => {
                setQuery("");
                setRoleFilter(undefined);
                setStatusFilter(undefined);
              }}
            >
              {t("adminUsers.clearFilters", "清除筛选")}
            </Button>
          )}
          <Typography.Text
            type="secondary"
            className={styles.resultCount}
            aria-live="polite"
          >
            {t("adminUsers.resultCount", "显示 {{count}} / {{total}} 位用户", {
              count: filteredUsers.length,
              total: users.length,
            })}
          </Typography.Text>
        </div>

        <Table<AdminUser>
          className={styles.userTable}
          rowKey="id"
          loading={loading}
          dataSource={filteredUsers}
          pagination={{
            pageSize: 20,
            hideOnSinglePage: true,
            showSizeChanger: false,
          }}
          scroll={{ x: 940 }}
          locale={{
            emptyText: hasFilters
              ? t("adminUsers.noMatches", "没有匹配的用户，请调整筛选条件")
              : t("adminUsers.empty", "暂无用户"),
          }}
          columns={[
            {
              title: t("account.nickname", "昵称"),
              key: "display_name",
              width: 190,
              render: (_, user) => (
                <div className={styles.userIdentity}>
                  <Avatar
                    className={styles.userAvatar}
                    size={34}
                    aria-hidden="true"
                  >
                    {userDisplayName(user).slice(0, 1).toUpperCase()}
                  </Avatar>
                  <div className={styles.identityText}>
                    {user.display_name?.trim() ? (
                      <Typography.Text strong>
                        {userDisplayName(user)}
                      </Typography.Text>
                    ) : (
                      <Typography.Text type="secondary">
                        {t("adminUsers.nicknameMissing", "未设置昵称")}
                      </Typography.Text>
                    )}
                    {user.department && (
                      <Typography.Text
                        type="secondary"
                        className={styles.department}
                      >
                        {user.department}
                      </Typography.Text>
                    )}
                  </div>
                </div>
              ),
            },
            {
              title: t("adminUsers.username", "用户名"),
              dataIndex: "username",
              width: 140,
              render: (username: string) => (
                <span className={styles.username}>{username}</span>
              ),
            },
            {
              title: t("adminUsers.role", "角色"),
              width: 160,
              render: (_, user) => (
                <Select
                  className={`${styles.roleSelect} ${
                    user.platform_role === "admin" ? styles.adminRole : ""
                  }`}
                  aria-label={`${userIdentityLabel(user)} ${t(
                    "adminUsers.role",
                    "角色",
                  )}`}
                  value={user.platform_role}
                  loading={pendingUsers[user.id] === "role"}
                  disabled={Boolean(pendingUsers[user.id])}
                  onChange={(value) => updateRole(user, value)}
                  options={roleOptions}
                />
              ),
            },
            {
              title: t("adminUsers.status", "状态"),
              width: 100,
              render: (_, user) => (
                <Tag
                  className={styles.statusTag}
                  icon={
                    user.status === "active" ? (
                      <CheckCircleOutlined />
                    ) : (
                      <StopOutlined />
                    )
                  }
                  color={user.status === "active" ? "success" : "default"}
                >
                  {user.status === "active"
                    ? t("adminUsers.active", "启用")
                    : t("adminUsers.disabled", "停用")}
                </Tag>
              ),
            },
            {
              title: t("adminUsers.loginStatus", "登录状态"),
              width: 175,
              render: (_, user) => (
                <Space direction="vertical" size={3}>
                  <Tag
                    className={styles.statusTag}
                    icon={
                      isLoginLocked(user) ? (
                        <LockOutlined />
                      ) : (
                        <CheckCircleOutlined />
                      )
                    }
                    color={isLoginLocked(user) ? "warning" : "success"}
                  >
                    {isLoginLocked(user)
                      ? t("adminUsers.loginLocked", {
                          seconds: remainingSeconds(user),
                        })
                      : t("adminUsers.loginUnlocked")}
                  </Tag>
                  {(user.login_failed_attempts ?? 0) > 0 && (
                    <Typography.Text
                      type="secondary"
                      className={styles.failureCount}
                    >
                      {t("adminUsers.failedAttempts", {
                        count: user.login_failed_attempts,
                      })}
                    </Typography.Text>
                  )}
                </Space>
              ),
            },
            {
              title: t("adminUsers.actions", "操作"),
              width: 200,
              render: (_, user) => {
                const pending = pendingUsers[user.id];
                const actions = [
                  {
                    key: "profile",
                    label: t("adminUsers.editProfile", "编辑资料"),
                    icon: <EditOutlined />,
                    onClick: () => openProfile(user),
                  },
                  {
                    key: "password",
                    label: t("adminUsers.resetPassword", "重置密码"),
                    icon: <KeyOutlined />,
                    onClick: () => setResettingUser(user),
                  },
                  {
                    key: "unlock",
                    label: t("adminUsers.unlock", "解锁登录"),
                    icon: <UnlockOutlined />,
                    onClick: () => unlockUser(user),
                    disabled:
                      user.status !== "active" ||
                      (!user.login_locked &&
                        !(user.login_failed_attempts ?? 0)),
                  },
                  {
                    key: "sessions",
                    label: t("adminUsers.revokeSessions", "撤销会话"),
                    icon: <LogoutOutlined />,
                    onClick: () => revokeSessions(user),
                  },
                  {
                    key: "status",
                    label:
                      user.status === "active"
                        ? t("adminUsers.disable", "停用")
                        : t("adminUsers.enable", "启用"),
                    icon:
                      user.status === "active" ? (
                        <StopOutlined />
                      ) : (
                        <CheckCircleOutlined />
                      ),
                    onClick: () => toggleStatus(user),
                    danger: user.status === "active",
                  },
                ];
                return (
                  <div className={styles.rowActions}>
                    {actions.map((action) => (
                      <Tooltip title={action.label} key={action.key}>
                        <span>
                          <Button
                            type="text"
                            size="small"
                            className={styles.actionButton}
                            aria-label={action.label}
                            icon={action.icon}
                            danger={action.danger}
                            loading={pending === action.key}
                            disabled={Boolean(pending) || action.disabled}
                            onClick={action.onClick}
                          />
                        </span>
                      </Tooltip>
                    ))}
                  </div>
                );
              },
            },
          ]}
        />
      </Card>

      <Modal
        title={t("adminUsers.create", "Create User")}
        open={createOpen}
        okText={t("common.create", "Create")}
        cancelText={t("common.cancel", "Cancel")}
        confirmLoading={creating}
        onOk={() => form.submit()}
        onCancel={() => {
          setCreateOpen(false);
          form.resetFields();
        }}
        destroyOnHidden
      >
        <Form<CreateAdminUserRequest>
          form={form}
          layout="vertical"
          initialValues={{ platform_role: "member" }}
          onFinish={(values) => void createUser(values)}
        >
          <Form.Item
            name="username"
            label={t("adminUsers.username", "Username")}
            rules={[{ required: true }]}
          >
            <Input autoComplete="off" />
          </Form.Item>
          <Form.Item
            name="password"
            label={t("adminUsers.initialPassword", "Initial Password")}
            rules={[{ required: true }]}
          >
            <Input.Password autoComplete="new-password" />
          </Form.Item>
          <Form.Item
            name="display_name"
            label={t("account.nickname", "昵称")}
            extra={t(
              "account.nicknameHelp",
              "用于平台内展示，登录时仍使用用户名。",
            )}
            rules={[
              {
                required: true,
                whitespace: true,
                message: t(
                  "account.nicknameRequired",
                  "请输入昵称，不能只包含空格",
                ),
              },
              { max: 128 },
            ]}
          >
            <Input
              maxLength={128}
              autoComplete="nickname"
              placeholder={t("account.nicknamePlaceholder", "例如：张三")}
            />
          </Form.Item>
          <Form.Item
            name="platform_role"
            label={t("adminUsers.role", "Role")}
            rules={[{ required: true }]}
          >
            <Select options={roleOptions} />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        title={t("adminUsers.editProfile", "Edit Profile")}
        open={Boolean(editingUser)}
        confirmLoading={saving}
        okText={t("common.save", "保存")}
        cancelText={t("common.cancel", "取消")}
        onOk={() => profileForm.submit()}
        onCancel={() => setEditingUser(null)}
        destroyOnHidden
      >
        <Form<AdminUserProfileInput>
          form={profileForm}
          layout="vertical"
          onFinish={(values) => void saveProfile(values)}
        >
          <Form.Item
            name="username"
            label={t("adminUsers.username", "Username")}
            rules={[{ required: true }]}
          >
            <Input />
          </Form.Item>
          <Form.Item
            name="display_name"
            label={t("account.nickname", "昵称")}
            extra={t(
              "account.nicknameHelp",
              "用于平台内展示，登录时仍使用用户名。",
            )}
            rules={[
              {
                required: true,
                whitespace: true,
                message: t(
                  "account.nicknameRequired",
                  "请输入昵称，不能只包含空格",
                ),
              },
              { max: 128 },
            ]}
          >
            <Input maxLength={128} autoComplete="nickname" />
          </Form.Item>
          <Form.Item
            name="email"
            label={t("account.email", "Email")}
            rules={[{ type: "email" }]}
          >
            <Input />
          </Form.Item>
          <Form.Item name="phone" label={t("account.phone", "Phone")}>
            <Input />
          </Form.Item>
          <Form.Item
            name="department"
            label={t("account.department", "Department")}
          >
            <Input />
          </Form.Item>
          <Form.Item
            name="job_title"
            label={t("account.jobTitle", "Job Title")}
          >
            <Input />
          </Form.Item>
          <Form.Item name="remark" label={t("account.remark", "Remark")}>
            <Input.TextArea rows={3} />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        title={t("adminUsers.resetPassword", "Reset Password")}
        open={Boolean(resettingUser)}
        confirmLoading={saving}
        okText={t("common.confirm", "确认")}
        cancelText={t("common.cancel", "取消")}
        onOk={() => passwordForm.submit()}
        onCancel={() => {
          setResettingUser(null);
          passwordForm.resetFields();
        }}
        destroyOnHidden
      >
        <Typography.Paragraph type="secondary">
          {resettingUser ? userIdentityLabel(resettingUser) : ""} ·{" "}
          {t(
            "adminUsers.resetPasswordHint",
            "All active sessions for this user will be revoked.",
          )}
        </Typography.Paragraph>
        <Form
          form={passwordForm}
          layout="vertical"
          onFinish={(values) => void resetPassword(values)}
        >
          <Form.Item
            name="new_password"
            label={t("account.newPassword", "New Password")}
            rules={[{ required: true }]}
          >
            <Input.Password autoComplete="new-password" />
          </Form.Item>
          <Form.Item
            name="confirm_password"
            label={t("account.confirmNewPassword", "Confirm New Password")}
            dependencies={["new_password"]}
            rules={[
              { required: true },
              ({ getFieldValue }) => ({
                validator(_, value) {
                  return value === getFieldValue("new_password")
                    ? Promise.resolve()
                    : Promise.reject(
                        new Error(
                          t(
                            "account.passwordMismatch",
                            "Passwords do not match",
                          ),
                        ),
                      );
                },
              }),
            ]}
          >
            <Input.Password autoComplete="new-password" />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  );
}
