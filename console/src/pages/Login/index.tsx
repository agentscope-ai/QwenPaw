import actionPaint from "@/styles/primaryAction.module.less";
import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate, useSearchParams } from "react-router-dom";
import { Button, Checkbox, Form, Input } from "antd";
import { SharedModal } from "../../components/interaction/SharedModal";
import { useAppMessage } from "../../hooks/useAppMessage";
import {
  Github,
  Globe2,
  Languages,
  LockKeyhole,
  ShieldAlert,
  UserRound,
} from "lucide-react";
import { authApi } from "../../api/modules/auth";
import { setAuthToken } from "../../api/config";
import { useTheme } from "../../contexts/ThemeContext";
import { getPostLoginHref } from "../../utils/navigationMode";
import { getConsoleAssetUrl } from "../../utils/runtimeBasePath";
import styles from "./index.module.less";

export default function LoginPage() {
  const { t, i18n } = useTranslation();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const { isDark } = useTheme();
  const [form] = Form.useForm();
  const termsRef = useRef<HTMLDivElement>(null);
  const [error, setError] = useState("");
  const [status, setStatus] = useState<"checking" | "ready" | "failed">(
    "checking",
  );
  const [retry, setRetry] = useState(0);
  const [loading, setLoading] = useState(false);
  const [isRegister, setIsRegister] = useState(false);
  const [hasUsers, setHasUsers] = useState(true);
  const [registrationEnabled, setRegistrationEnabled] = useState(false);
  const [invitationEnabled, setInvitationEnabled] = useState(false);
  const [isHub, setIsHub] = useState(false);
  const [disclaimerAccepted, setDisclaimerAccepted] = useState(false);
  const [termsOpen, setTermsOpen] = useState(false);
  const [termsRead, setTermsRead] = useState(false);
  const [pendingCredentials, setPendingCredentials] = useState<{
    username: string;
    password: string;
    invite_code?: string;
  } | null>(null);
  const { message } = useAppMessage();
  const rawRedirect = searchParams.get("redirect") || "/chat";
  const redirect =
    rawRedirect.startsWith("/") && !rawRedirect.startsWith("//")
      ? rawRedirect
      : "/chat";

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
    let active = true;
    authApi
      .getStatus()
      .then((res) => {
        if (!active) return;
        if (!res.enabled) {
          finishNavigation(redirect);
          return;
        }
        setStatus("ready");
        setHasUsers(res.has_users);
        setRegistrationEnabled(Boolean(res.registration_enabled));
        setIsHub(res.mode === "hub");
        setInvitationEnabled(res.registration_mode === "invite");
        if (!res.has_users) {
          setIsRegister(true);
        }
      })
      .catch(() => {
        if (active) setStatus("failed");
      });
    return () => {
      active = false;
    };
  }, [finishNavigation, redirect, retry]);

  const submitCredentials = async (values: {
    username: string;
    password: string;
    invite_code?: string;
  }) => {
    setError("");
    setLoading(true);
    try {
      if (isRegister) {
        const res = await authApi.register(
          values.username,
          values.password,
          values.invite_code,
        );
        if (res.token) {
          setAuthToken(res.token);
          message.success(t("login.registerSuccess"));
          finishNavigation(redirect);
        }
      } else {
        const res = await authApi.login(values.username, values.password);
        if (res.token) {
          setAuthToken(res.token);
          finishNavigation(redirect);
        } else {
          message.info(t("login.authNotEnabled"));
          finishNavigation(redirect);
        }
      }
    } catch (err) {
      setError(
        err instanceof Error && err.message
          ? err.message
          : t(isRegister ? "login.registerFailed" : "login.failed"),
      );
    } finally {
      setLoading(false);
    }
  };

  const onFinish = async (values: {
    username: string;
    password: string;
    invite_code?: string;
  }) => {
    if (loading || status !== "ready") return;
    if (isHub && !disclaimerAccepted) {
      setPendingCredentials(values);
      openTerms();
      return;
    }
    await submitCredentials(values);
  };

  const openTerms = () => {
    setTermsRead(false);
    setTermsOpen(true);
  };

  const acceptTerms = () => {
    if (!termsRead) {
      return;
    }
    setDisclaimerAccepted(true);
    setTermsOpen(false);
    if (pendingCredentials) {
      const credentials = pendingCredentials;
      setPendingCredentials(null);
      void submitCredentials(credentials);
    }
  };

  const cancelTerms = () => {
    setTermsOpen(false);
    setPendingCredentials(null);
  };

  const isChinese = (i18n.resolvedLanguage || i18n.language || "en").startsWith(
    "zh",
  );

  const switchHubLanguage = () => {
    const language = isChinese ? "en" : "zh";
    void i18n.changeLanguage(language);
    localStorage.setItem("language", language);
  };

  return (
    <main className={styles.page}>
      <div className={styles.card}>
        <header className={styles.header}>
          <img
            src={getConsoleAssetUrl(
              isDark ? "logo-dark.svg" : "logo-light.svg",
            )}
            alt="QwenPaw"
            className={styles.logo}
          />
          <h1 className={styles.loginTitle}>
            {t(isRegister ? "login.registerTitle" : "login.submit")}
          </h1>
          {!hasUsers && (
            <p className={styles.loginHint}>{t("login.firstUserHint")}</p>
          )}
        </header>

        {status === "failed" ? (
          <div role="alert" className={styles.retry}>
            {t("communityPage.loadError")}
            <Button
              autoFocus
              onClick={() => {
                setStatus("checking");
                setRetry((value) => value + 1);
              }}
            >
              {t("common.retry")}
            </Button>
          </div>
        ) : (
          <Form
            form={form}
            onValuesChange={() => setError("")}
            onFinishFailed={({ errorFields }) => {
              if (errorFields.length) form.focusField(errorFields[0].name);
            }}
            layout="vertical"
            onFinish={onFinish}
            autoComplete="off"
            size="large"
          >
            <Form.Item
              name="username"
              rules={[{ required: true, message: t("login.usernameRequired") }]}
            >
              <Input
                prefix={
                  <UserRound
                    size={16}
                    style={{
                      color: "var(--app-text-secondary)",
                    }}
                  />
                }
                autoComplete="username"
                placeholder={t("login.usernamePlaceholder")}
                aria-label={t("login.usernamePlaceholder")}
                autoFocus
              />
            </Form.Item>

            <Form.Item
              name="password"
              rules={[{ required: true, message: t("login.passwordRequired") }]}
            >
              <Input.Password
                prefix={
                  <LockKeyhole
                    size={16}
                    style={{
                      color: "var(--app-text-secondary)",
                    }}
                  />
                }
                autoComplete={isRegister ? "new-password" : "current-password"}
                aria-label={t("login.passwordPlaceholder")}
                placeholder={t("login.passwordPlaceholder")}
              />
            </Form.Item>

            {isRegister && hasUsers && invitationEnabled && (
              <Form.Item
                name="invite_code"
                messageVariables={{ label: t("login.invitationCode") }}
                rules={[{ required: true }]}
              >
                <Input
                  autoComplete="off"
                  aria-label={t("login.invitationCode")}
                  maxLength={128}
                  placeholder={t("login.invitationCode")}
                />
              </Form.Item>
            )}
            {isHub && (
              <div className={styles.hubDisclaimer}>
                <div className={styles.disclaimerHeading}>
                  <ShieldAlert size={16} aria-hidden="true" />
                  <span>{t("login.hubDisclaimerTitle")}</span>
                </div>
                <ul className={styles.disclaimerPoints}>
                  {[1, 2, 3].map((point) => (
                    <li key={point}>{t(`login.hubDisclaimerPoint${point}`)}</li>
                  ))}
                </ul>
                <Checkbox
                  checked={disclaimerAccepted}
                  aria-label={t("login.hubDisclaimerAccept")}
                  onChange={(event) => {
                    if (event.target.checked) {
                      openTerms();
                      return;
                    }
                    setDisclaimerAccepted(false);
                  }}
                />
                <span className={styles.consentText}>
                  {t("login.hubDisclaimerAcceptPrefix")}
                  <button type="button" onClick={openTerms}>
                    {t("login.hubTerms")}
                  </button>
                </span>
              </div>
            )}

            {error && (
              <div role="alert" className={styles.error}>
                {error}
              </div>
            )}
            <Form.Item style={{ marginBottom: 0, marginTop: 8 }}>
              <Button
                type="primary"
                htmlType="submit"
                aria-label={t(isRegister ? "login.register" : "login.submit")}
                loading={loading || status === "checking"}
                block
                className={`${styles.submit} ${actionPaint.primary}`}
              >
                {t(isRegister ? "login.register" : "login.submit")}
              </Button>
            </Form.Item>
          </Form>
        )}
        {hasUsers && registrationEnabled && (
          <Button
            type="link"
            block
            disabled={loading}
            onClick={() => {
              setError("");
              setIsRegister((current) => !current);
              form.focusField("username");
            }}
            className={styles.switchMode}
          >
            {isRegister ? t("login.returnToSignIn") : t("login.createAccount")}
          </Button>
        )}
        {isHub && (
          <nav className={styles.hubLinks} aria-label={t("login.hubLinks")}>
            <a
              href="https://github.com/agentscope-ai/QwenPaw"
              target="_blank"
              rel="noopener noreferrer"
            >
              <Github size={14} strokeWidth={1.8} aria-hidden="true" />
              GitHub
            </a>
            <span aria-hidden="true" />
            <a
              href="https://qwenpaw.agentscope.io/"
              target="_blank"
              rel="noopener noreferrer"
            >
              <Globe2 size={14} strokeWidth={1.8} aria-hidden="true" />
              {t("login.officialWebsite")}
            </a>
            <span aria-hidden="true" />
            <button
              type="button"
              aria-label={t("login.switchLanguage")}
              onClick={switchHubLanguage}
            >
              <Languages size={14} strokeWidth={1.8} aria-hidden="true" />
              {isChinese ? "English" : "简体中文"}
            </button>
          </nav>
        )}
      </div>
      {isHub && (
        <SharedModal
          className={styles.termsModal}
          open={termsOpen}
          title={t("login.hubTermsTitle")}
          onCancel={cancelTerms}
          footer={
            <Button type="primary" disabled={!termsRead} onClick={acceptTerms}>
              {t("login.hubTermsAgree")}
            </Button>
          }
          afterOpenChange={(open) => {
            if (open) termsRef.current?.focus();
          }}
          width={620}
          destroyOnHidden
        >
          <div
            ref={termsRef}
            tabIndex={0}
            role="region"
            aria-label={t("login.hubTermsTitle")}
            className={styles.termsScroll}
            onScroll={(event) => {
              const target = event.currentTarget;
              const remaining =
                target.scrollHeight - target.scrollTop - target.clientHeight;
              if (remaining <= 4) {
                setTermsRead(true);
              }
            }}
          >
            <p className={styles.termsLead}>{t("login.hubTermsLead")}</p>
            {[1, 2, 3, 4, 5, 6].map((section) => (
              <section key={section}>
                <h3>{t(`login.hubTermsSection${section}Title`)}</h3>
                <p>{t(`login.hubTermsSection${section}Body`)}</p>
              </section>
            ))}
            <p className={styles.termsEnd}>{t("login.hubTermsEnd")}</p>
          </div>
          {!termsRead && (
            <p className={styles.scrollHint}>{t("login.hubTermsScrollHint")}</p>
          )}
        </SharedModal>
      )}
    </main>
  );
}
