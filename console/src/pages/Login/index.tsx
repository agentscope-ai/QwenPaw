import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate, useSearchParams } from "react-router-dom";
import { Alert, Button, ConfigProvider, Form, Input } from "antd";
import { useAppMessage } from "../../hooks/useAppMessage";
import {
  LockOutlined,
  UserOutlined,
  SafetyCertificateOutlined,
  ArrowRightOutlined,
} from "@ant-design/icons";
import LoginConnections from "./LoginConnections";
import styles from "./index.module.less";
import AuthBootstrapStatus from "../../components/AuthBootstrapStatus";
import { useAuthStore } from "../../stores/authStore";
import { useTheme } from "../../contexts/ThemeContext";
import {
  getPostLoginHref,
  resolveLoginRedirect,
} from "../../utils/navigationMode";
import { PRODUCT_NAME } from "../../config/brand";
import { AuthResponseError } from "../../api/authErrors";
import { interactionErrorText } from "../../utils/interactionText";

export default function LoginPage() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const { isDark } = useTheme();
  const [loading, setLoading] = useState(false);
  const [isRegister, setIsRegister] = useState(false);
  const [feedback, setFeedback] = useState<{
    username: string;
    code: string;
    remaining?: number;
    deadline?: number;
    message: string;
  } | null>(null);
  const [now, setNow] = useState(Date.now);
  const [username, setUsername] = useState("");
  const hasUsers = useAuthStore((state) => state.hasUsers);
  const phase = useAuthStore((state) => state.phase);
  const bootstrap = useAuthStore((state) => state.bootstrap);
  const { message } = useAppMessage();
  const login = useAuthStore((state) => state.login);
  const register = useAuthStore((state) => state.register);
  const redirect =
    resolveLoginRedirect(searchParams.get("redirect")) ?? "/chat";

  const finishNavigation = useCallback(
    (target: string) => {
      const osHref = getPostLoginHref(window.location.pathname, target);
      if (osHref) {
        window.location.replace(osHref);
        return;
      }
      navigate(target, { replace: true });
    },
    [navigate],
  );

  useEffect(() => {
    if (phase === "loading") void bootstrap();
    if (phase === "authenticated" || phase === "disabled")
      finishNavigation(redirect);
  }, [phase, bootstrap, finishNavigation, redirect]);

  useEffect(() => {
    setIsRegister(!hasUsers);
  }, [hasUsers]);

  useEffect(() => {
    if (!feedback?.deadline) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [feedback?.deadline]);

  const visibleFeedback =
    feedback &&
    (feedback.username === username.trim() ||
      feedback.code === "ip_locked" ||
      feedback.code === "login_rate_limited")
      ? feedback
      : null;
  const retrySeconds = Math.max(
    0,
    Math.ceil(((visibleFeedback?.deadline ?? 0) - now) / 1000),
  );
  const countdown = `${Math.floor(retrySeconds / 60)}:${String(
    retrySeconds % 60,
  ).padStart(2, "0")}`;

  const onFinish = async (values: {
    username: string;
    password: string;
    display_name?: string;
  }) => {
    if (retrySeconds > 0) return;
    setLoading(true);
    try {
      if (isRegister) {
        await register(
          values.username,
          values.password,
          values.display_name?.trim() || undefined,
        );
        message.success(t("login.registerSuccess"));
        finishNavigation(redirect);
      } else {
        await login(values.username, values.password);
        finishNavigation(redirect);
      }
    } catch (err) {
      const detail =
        err instanceof AuthResponseError &&
        err.detail &&
        typeof err.detail === "object"
          ? (err.detail as Record<string, unknown>)
          : {};
      const errorMsg = interactionErrorText(
        err instanceof Error
          ? err.message
          : t(isRegister ? "login.registerFailed" : "login.failed"),
      );
      const seconds =
        typeof detail.retry_after_seconds === "number" &&
        Number.isFinite(detail.retry_after_seconds)
          ? Math.max(0, detail.retry_after_seconds)
          : 0;
      const remaining =
        typeof detail.remaining_attempts === "number"
          ? Math.max(0, detail.remaining_attempts)
          : undefined;
      const receivedAt = Date.now();
      setNow(receivedAt);
      setFeedback({
        username: values.username.trim(),
        code: String(detail.code ?? ""),
        remaining,
        deadline: seconds > 0 ? receivedAt + seconds * 1000 : undefined,
        message: errorMsg,
      });
      message.error(errorMsg);
    } finally {
      setLoading(false);
    }
  };

  if (phase !== "anonymous") return <AuthBootstrapStatus />;

  return (
    <ConfigProvider
      theme={{ token: { colorPrimary: isDark ? "#75a6ff" : "#245fe5" } }}
    >
      <div className={`${styles.page} ${isDark ? styles.dark : ""}`}>
        <aside className={styles.story} aria-label="平台介绍">
          <div className={styles.storyHeader}>
            <div className={styles.brand}>
              <span className={styles.brandSymbol}>W</span>
              {PRODUCT_NAME}
            </div>
            <span className={styles.headerTag}>智能协作平台</span>
          </div>
          <div className={styles.intro}>
            <p className={styles.eyebrow}>
              <span /> KNOWLEDGE IN MOTION
            </p>
            <h1>
              连接知识，
              <br />
              <em>让想法成为行动。</em>
            </h1>
            <p>
              知识随时可用，智能触手可及。
              <br />
              让团队的每一次协作，都从这里开始。
            </p>
          </div>
          <LoginConnections />
          <p className={styles.storyFooter}>
            <span>知识有归属 · 协作有边界</span>
            <span>WELDONAGENT WORKSPACE</span>
          </p>
        </aside>
        <section className={styles.formArea} aria-label="账户登录">
          <div className={styles.formCard}>
            <div className={`${styles.brand} ${styles.mobileBrand}`}>
              <span className={styles.brandSymbol}>W</span>
              {PRODUCT_NAME}
            </div>
            <div className={styles.formEyebrow}>
              <span className={styles.statusDot} /> 你的智能工作空间
            </div>
            <div className={styles.formHeader}>
              <h2>
                {isRegister ? t("login.registerTitle") : t("login.title")}
              </h2>
              <p>
                {!hasUsers
                  ? t("login.firstUserHint")
                  : "欢迎回来，使用你的平台账户继续。"}
              </p>
            </div>

            <Form
              layout="vertical"
              onFinish={onFinish}
              onValuesChange={(changed) => {
                if ("username" in changed)
                  setUsername(String(changed.username ?? ""));
              }}
              className={styles.loginForm}
              autoComplete="on"
              size="large"
            >
              <Form.Item
                name="username"
                label={t("login.usernameLabel", "用户名")}
                rules={[
                  { required: true, message: t("login.usernameRequired") },
                ]}
              >
                <Input
                  prefix={
                    <UserOutlined
                      style={{
                        color: isDark ? "rgba(255,255,255,0.45)" : undefined,
                      }}
                    />
                  }
                  placeholder={t("login.usernamePlaceholder")}
                  autoComplete="username"
                  autoFocus
                />
              </Form.Item>

              {isRegister && (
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
                    prefix={<UserOutlined />}
                    maxLength={128}
                    placeholder={t("account.nicknamePlaceholder", "例如：张三")}
                    autoComplete="nickname"
                  />
                </Form.Item>
              )}

              <Form.Item
                name="password"
                label={t("login.passwordLabel", "密码")}
                rules={[
                  { required: true, message: t("login.passwordRequired") },
                ]}
              >
                <Input.Password
                  prefix={
                    <LockOutlined
                      style={{
                        color: isDark ? "rgba(255,255,255,0.45)" : undefined,
                      }}
                    />
                  }
                  placeholder={t("login.passwordPlaceholder")}
                  autoComplete={
                    isRegister ? "new-password" : "current-password"
                  }
                />
              </Form.Item>

              <Form.Item style={{ marginBottom: 0, marginTop: 8 }}>
                {visibleFeedback && (
                  <Alert
                    role="alert"
                    showIcon
                    type={
                      retrySeconds > 0
                        ? "warning"
                        : visibleFeedback.deadline
                        ? "info"
                        : "error"
                    }
                    style={{ marginBottom: 16 }}
                    message={
                      retrySeconds > 0
                        ? t("login.lockedCountdown", { time: countdown })
                        : visibleFeedback.deadline
                        ? t("login.lockExpired")
                        : visibleFeedback.remaining !== undefined
                        ? t("login.remainingAttempts", {
                            count: visibleFeedback.remaining,
                          })
                        : visibleFeedback.message
                    }
                    description={
                      retrySeconds > 0 ? (
                        <>
                          {t("login.lockedHelp")}
                          {visibleFeedback.code === "account_locked" && (
                            <Button
                              block
                              htmlType="button"
                              style={{ marginTop: 8 }}
                              onClick={() => setFeedback(null)}
                            >
                              {t(
                                "login.retryAfterUnlock",
                                "管理员已解锁，重新尝试",
                              )}
                            </Button>
                          )}
                        </>
                      ) : undefined
                    }
                  />
                )}
                <Button
                  type="primary"
                  htmlType="submit"
                  loading={loading}
                  disabled={retrySeconds > 0}
                  block
                  className={styles.submit}
                >
                  {isRegister ? t("login.register") : t("login.submit")}
                  {!loading && <ArrowRightOutlined aria-hidden="true" />}
                </Button>
              </Form.Item>
            </Form>
            <p className={styles.formFooter}>
              <SafetyCertificateOutlined />
              <span>
                账户由平台统一管理。如需开通账户或重置密码，请联系管理员。
              </span>
            </p>
          </div>
        </section>
      </div>
    </ConfigProvider>
  );
}
