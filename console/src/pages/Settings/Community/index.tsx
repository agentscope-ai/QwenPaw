import { useCallback, useEffect, useRef, useState } from "react";
import {
  Alert,
  Avatar,
  Button,
  Input,
  type InputRef,
  Spin,
  Switch,
} from "antd";
import { ChevronDown, ChevronRight, Mail, RefreshCw } from "lucide-react";
import { useTranslation } from "react-i18next";
import {
  communityConnectionApi,
  type CommunityConnectionStatus,
} from "../../../api/modules/community";
import { PageHeader } from "../../../components/PageHeader";
import { notifyInboxChanged } from "../../../utils/inboxEvents";
import { ActionConfirmation } from "@/components/interaction/ActionConfirmation";
import {
  reserveAuthorizationWindow,
  openAuthorizationUrl,
} from "@/utils/communityAuthorization";
import { communityErrorKey } from "@/utils/communityError";
import styles from "./index.module.less";

const kinds = [
  "comments",
  "mentions",
  "interactions",
  "feedback",
  "notifications",
];

export default function CommunitySettings() {
  const { t } = useTranslation();

  const [status, setStatus] = useState<CommunityConnectionStatus | null>(null);
  const [error, setError] = useState<string>();
  const [busy, setBusy] = useState<string>();
  const [failure, setFailure] = useState<{ target: string; key: string }>();
  const [expanded, setExpanded] = useState<boolean>();
  const edit = useRef<HTMLButtonElement>(null);
  const heading = useRef<HTMLDivElement>(null);
  const latestStatus = useRef<CommunityConnectionStatus | null>(null);
  const [decision, setDecision] = useState<{
    clear: boolean;
    name?: string;
    id?: string;
    saved?: string;
  }>();
  const opener = useRef<HTMLElement | null>(null);
  useEffect(() => {
    const trigger = opener.current;
    if (!decision && trigger) {
      opener.current = null;
      if (trigger.isConnected && !trigger.matches(":disabled")) trigger.focus();
      else
        (edit.current && !edit.current.disabled
          ? edit.current
          : heading.current
        )?.focus();
    }
  }, [decision, busy]);
  const [account, setAccount] = useState<string | null>(null);
  const [password, setPassword] = useState("");
  const passwordInput = useRef<InputRef>(null);
  const loginForm = useRef<HTMLFormElement>(null);
  const feedbackRef = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    if (busy || !failure) return;
    const active = document.activeElement;
    if (
      failure.target === "login" &&
      (active === document.body || loginForm.current?.contains(active))
    ) {
      passwordInput.current?.focus();
      feedbackRef.current?.scrollIntoView?.({ block: "nearest" });
    } else if (
      active?.getAttribute("aria-describedby") === "community-feedback"
    ) {
      feedbackRef.current?.parentElement?.scrollIntoView?.({
        block: "nearest",
      });
    }
  }, [busy, failure]);
  const popup = useRef<Window | null>(null);
  const blankPopup = useRef(false);
  const mounted = useRef(true);
  const statusRequest = useRef<AbortController | null>(null);
  const actionPending = useRef(false);
  const observedAccount = useRef<string | null | undefined>(undefined);
  const refresh = useCallback(async (force = false) => {
    if (!mounted.current || (actionPending.current && !force)) return;
    if (statusRequest.current && !force) return;
    statusRequest.current?.abort();
    const controller = new AbortController();
    statusRequest.current = controller;
    try {
      const next = await communityConnectionApi.status(controller.signal);
      if (mounted.current && !controller.signal.aborted) {
        const accountId = next.account?.id ?? null;
        if (
          observedAccount.current !== undefined &&
          observedAccount.current !== accountId
        ) {
          notifyInboxChanged({ clearSources: ["community"] });
        }
        if (
          latestStatus.current &&
          (latestStatus.current.account?.id !== next.account?.id ||
            latestStatus.current.saved_account !== next.saved_account ||
            latestStatus.current.password_saved !== next.password_saved)
        ) {
          setAccount(null);
          setPassword("");
          setExpanded(undefined);
          setFailure(undefined);
        }
        if (
          latestStatus.current?.credential_state !== next.credential_state ||
          latestStatus.current?.status !== next.status
        )
          setExpanded(undefined);
        latestStatus.current = next;
        observedAccount.current = accountId;
        setStatus(next);
        setError(undefined);
        return next;
      }
    } catch (err) {
      if (mounted.current && !controller.signal.aborted)
        setError(communityErrorKey(err));
    } finally {
      if (statusRequest.current === controller) statusRequest.current = null;
    }
  }, []);
  useEffect(() => {
    mounted.current = true;
    void refresh();
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") void refresh();
    }, 3000);
    return () => {
      mounted.current = false;
      window.clearInterval(timer);
      statusRequest.current?.abort();
      if (blankPopup.current) popup.current?.close();
    };
  }, [refresh]);

  const report = (target: string, err: unknown) => {
    if (mounted.current) setFailure({ target, key: communityErrorKey(err) });
  };
  const run = async (target: string, action: () => Promise<unknown>) => {
    if (actionPending.current) return;
    actionPending.current = true;
    statusRequest.current?.abort();
    setFailure(undefined);
    setBusy(target);
    try {
      await action();
      const next = await refresh(true);
      if (target === "login" && next?.status === "connected")
        setExpanded(false);
    } catch (err) {
      report(target, err);
    } finally {
      actionPending.current = false;
      if (mounted.current) setBusy(undefined);
    }
  };
  const connect = () => {
    if (actionPending.current) return;
    try {
      popup.current = reserveAuthorizationWindow(t("community.waiting"));
      blankPopup.current = !!popup.current;
    } catch (err) {
      report("auth", err);
      return;
    }
    void run("auth", async () => {
      try {
        const flow = await communityConnectionApi.start();
        if (!mounted.current) {
          await communityConnectionApi.cancel(flow.flow_id);
          return;
        }
        try {
          await openAuthorizationUrl(flow.authorize_url, popup.current);
          blankPopup.current = false;
        } catch (err) {
          await communityConnectionApi.cancel(flow.flow_id).catch(() => {});
          throw err;
        }
      } catch (err) {
        popup.current?.close();
        popup.current = null;
        throw err;
      }
    });
  };
  const pending = status?.authorization;
  const connected = status?.status === "connected";
  const unavailable =
    status?.status === "not_configured" ||
    status?.status === "unsupported_remote";
  const identity = status?.account?.display_name || status?.account?.id;
  const saved = status?.password_saved ? status.saved_account : undefined;
  const loginAccount = account ?? status?.saved_account ?? "";
  const reuse = !!saved && loginAccount.trim() === saved;
  const open =
    expanded ??
    ((!connected && (!status?.local_login_supported || unavailable)) ||
      status?.credential_state === "rejected" ||
      status?.credential_state === "unreadable");
  const selected = status?.message_types ?? kinds;
  const locked = !connected || !status?.messages_enabled;
  const feedback = (target: string) =>
    failure?.target === target ? (
      <span
        id="community-feedback"
        ref={feedbackRef}
        role="alert"
        className={styles.failure}
        title={t(failure.key)}
      >
        {target === "master" || kinds.includes(target)
          ? t("community.unsaved")
          : t(failure.key)}
      </span>
    ) : null;
  const confirmRemoval = (clear: boolean, trigger: HTMLElement) => {
    opener.current = trigger;
    setDecision({ clear, name: identity, id: status?.account?.id, saved });
  };
  const remove = async () => {
    if (!decision || actionPending.current) return;
    const latest = latestStatus.current;
    if (
      latest?.account?.id !== decision.id ||
      (latest?.password_saved ? latest.saved_account : undefined) !==
        decision.saved ||
      (decision.clear ? !latest?.password_saved : latest?.authorization)
    ) {
      setError("communityErrors.connectionChanged");
      setDecision(undefined);
      return;
    }
    await run(decision.clear ? "clear" : "disconnect", async () => {
      if (decision.clear) {
        await communityConnectionApi.clearPassword();
        if (mounted.current) {
          setAccount(null);
          setPassword("");
        }
      } else {
        await communityConnectionApi.disconnect();
        popup.current?.close();
        popup.current = null;
        observedAccount.current = null;
        notifyInboxChanged({ clearSources: ["community"] });
      }
    });
    if (mounted.current) setDecision(undefined);
  };
  const togglePassword = () => {
    if (open) {
      setAccount(null);
      setPassword("");
      edit.current?.focus();
    }
    setFailure(undefined);
    setExpanded(!open);
  };
  const preference = (key: string, label: string, checked: boolean) => (
    <div className={styles.preference}>
      {feedback(key)}
      <Switch
        aria-label={label}
        aria-describedby={
          failure?.target === key ? "community-feedback" : undefined
        }
        checked={checked}
        disabled={locked || (!!busy && busy !== key)}
        aria-disabled={locked || !!busy}
        onChange={(value) =>
          void run(key, () =>
            key === "master"
              ? communityConnectionApi.setSync(value)
              : communityConnectionApi.setMessageTypes(
                  value
                    ? [...selected, key]
                    : selected.filter((item) => item !== key),
                ),
          )
        }
      />
    </div>
  );
  return (
    <div className={styles.page} data-settings-frame="">
      {decision && (
        <ActionConfirmation
          title={t(
            decision.clear
              ? "community.clearPassword"
              : "community.disconnectTitle",
          )}
          confirmLabel={t(
            decision.clear ? "community.clearPassword" : "community.disconnect",
          )}
          danger
          busy={!!busy}
          onClose={() => setDecision(undefined)}
          onConfirm={() => void remove()}
        >
          <div className={styles.confirm}>
            <strong>{decision.clear ? decision.saved : decision.name}</strong>
            <div>
              {t(
                decision.clear
                  ? "community.clearPasswordDescription"
                  : "community.disconnectDescription",
              )}
            </div>
            {!decision.clear && decision.saved && (
              <div>{t("community.retained", { account: decision.saved })}</div>
            )}
            {decision.clear && decision.name && (
              <div>{t("community.connectedAs", { name: decision.name })}</div>
            )}
          </div>
        </ActionConfirmation>
      )}
      <PageHeader current={t("community.title")} />
      <div className={styles.content}>
        {error && (
          <Alert
            type="error"
            showIcon
            message={t(error)}
            action={
              <Button onClick={() => void refresh()}>
                {t("community.retry")}
              </Button>
            }
          />
        )}
        {!status && !error && <Spin />}
        {status && (
          <>
            {unavailable && (
              <Alert
                showIcon
                type="info"
                message={t(`community.${status.status}`)}
              />
            )}
            <section
              className={styles.panel}
              aria-label={t("community.account")}
            >
              <div className={styles.row}>
                <div className={styles.identity} ref={heading} tabIndex={-1}>
                  <Avatar size={44} src={status.account?.avatar_url}>
                    {identity ? Array.from(identity)[0] : undefined}
                  </Avatar>
                  <div>
                    <strong>{identity || t("community.disconnected")}</strong>
                    <div className={styles.meta}>
                      {connected && (
                        <span className={styles.online}>
                          {t("community.connected")}
                        </span>
                      )}{" "}
                      {t("community.scope")}
                    </div>
                  </div>
                </div>
                {pending ? (
                  <div className={styles.actions}>
                    <span>{t("community.waiting")}</span>
                    <Button
                      disabled={!!busy}
                      onClick={() => {
                        setFailure(undefined);
                        void openAuthorizationUrl(
                          pending.authorize_url,
                          null,
                        ).catch((err) => report("auth", err));
                      }}
                    >
                      {t("community.reopen")}
                    </Button>
                    <Button
                      disabled={!!busy}
                      onClick={() =>
                        void run("auth", async () => {
                          await communityConnectionApi.cancel(pending.flow_id);
                          popup.current?.close();
                          popup.current = null;
                        })
                      }
                    >
                      {t("common.cancel")}
                    </Button>
                  </div>
                ) : (
                  <div className={styles.actions}>
                    {(!status.password_login_supported ||
                      status.local_login_supported) && (
                      <Button
                        type={identity ? "default" : "primary"}
                        disabled={
                          !!busy ||
                          unavailable ||
                          status.local_login_supported === false
                        }
                        onClick={connect}
                      >
                        {t(
                          status.password_login_supported
                            ? "community.browserConnect"
                            : connected
                            ? "community.switchAccount"
                            : "community.connect",
                        )}
                      </Button>
                    )}
                    {status.account && (
                      <Button
                        type="text"
                        danger
                        className={styles.disconnect}
                        disabled={!!busy}
                        onClick={(e) => confirmRemoval(false, e.currentTarget)}
                      >
                        {t("community.disconnect")}
                      </Button>
                    )}
                  </div>
                )}
              </div>
              {feedback("auth")}
              {feedback("disconnect")}
              {status.status === "expired" && (
                <Alert
                  type="warning"
                  showIcon
                  message={t("community.expired")}
                />
              )}
              {status.password_login_supported && (
                <>
                  {status.credential_state === "paused" && (
                    <Alert
                      showIcon
                      type="warning"
                      message={t("community.passwordPaused")}
                    />
                  )}
                  {status.credential_state === "rejected" && (
                    <Alert
                      showIcon
                      type="warning"
                      message={t("community.passwordRejected")}
                    />
                  )}
                  {status.credential_state === "unreadable" && (
                    <Alert
                      showIcon
                      type="warning"
                      message={t("community.passwordUnreadable")}
                    />
                  )}
                  <div className={styles.line}>
                    <div className={styles.row}>
                      <Button
                        type="text"
                        ref={edit}
                        aria-expanded={open}
                        disabled={!!busy}
                        onClick={togglePassword}
                        icon={
                          open ? (
                            <ChevronDown size={16} />
                          ) : (
                            <ChevronRight size={16} />
                          )
                        }
                      >
                        {t("community.passwordTitle")}
                      </Button>
                      {saved && (
                        <span className={styles.meta}>
                          {open ||
                          !connected ||
                          status.credential_state === "paused" ||
                          status.credential_state === "rejected" ||
                          status.credential_state === "unreadable"
                            ? t("community.savedFor", { account: saved })
                            : t("community.passwordSaved")}
                        </span>
                      )}
                    </div>
                    {open && (
                      <form
                        ref={loginForm}
                        className={styles.passwordForm}
                        onChange={() => {
                          if (failure?.target === "login")
                            setFailure(undefined);
                        }}
                        onKeyDown={(event) => {
                          if (event.key === "Escape" && !busy) {
                            event.stopPropagation();
                            togglePassword();
                          }
                        }}
                        onSubmit={(event) => {
                          event.preventDefault();
                          if (!loginAccount.trim() || (!password && !reuse))
                            return;
                          if (actionPending.current) return;
                          setPassword("");
                          void run("login", async () => {
                            await communityConnectionApi.connectPassword(
                              loginAccount.trim(),
                              password,
                            );
                            if (mounted.current) setAccount(null);
                          });
                        }}
                      >
                        <p>{t("community.passwordHelp")}</p>
                        <label htmlFor="community-login-account">
                          {t("community.loginAccount")}
                        </label>
                        <Input
                          id="community-login-account"
                          autoComplete="username"
                          maxLength={320}
                          value={loginAccount}
                          disabled={!!busy}
                          onChange={(event) => setAccount(event.target.value)}
                        />
                        <label htmlFor="community-login-password">
                          {t("community.loginPassword")}
                        </label>
                        <Input.Password
                          ref={passwordInput}
                          aria-describedby={
                            failure?.target === "login"
                              ? "community-feedback"
                              : undefined
                          }
                          id="community-login-password"
                          autoComplete="current-password"
                          maxLength={4096}
                          value={password}
                          disabled={!!busy}
                          onChange={(event) => setPassword(event.target.value)}
                          placeholder={
                            reuse
                              ? t("community.savedPasswordPlaceholder")
                              : undefined
                          }
                        />
                        {feedback("login")}
                        {identity && loginAccount.trim() && (
                          <p className={styles.impact}>
                            {t("community.replaceImpact", {
                              name: identity,
                              account: loginAccount.trim(),
                            })}
                          </p>
                        )}
                        {saved && loginAccount.trim() && !reuse && (
                          <p>
                            {t("community.replaceSaved", { account: saved })}
                          </p>
                        )}
                        <div className={styles.actions}>
                          <Button
                            type="primary"
                            htmlType="submit"
                            loading={busy === "login"}
                            disabled={
                              !!busy ||
                              !loginAccount.trim() ||
                              (!password && !reuse)
                            }
                          >
                            {t("community.saveAndConnect")}
                          </Button>
                          {status.password_saved && (
                            <Button
                              type="text"
                              danger
                              disabled={!!busy}
                              onClick={(e) =>
                                confirmRemoval(true, e.currentTarget)
                              }
                            >
                              {t("community.clearPassword")}
                            </Button>
                          )}
                        </div>
                        {feedback("clear")}
                      </form>
                    )}
                  </div>
                </>
              )}
            </section>
            <section
              className={styles.panel}
              aria-label={t("community.syncTitle")}
            >
              <div>
                <div className={styles.row}>
                  <h2>
                    <Mail size={18} />
                    {t("community.syncTitle")}
                  </h2>
                  {preference(
                    "master",
                    t("community.syncTitle"),
                    status.sync_enabled,
                  )}
                </div>
                <p>
                  {locked ? (
                    t(
                      connected
                        ? "community.messagesUnavailable"
                        : "community.connectFirst",
                    )
                  ) : status.sync_enabled ? (
                    <>
                      {t("community.syncDescription")}{" "}
                      {t("community.pauseKeepsMessages")}
                    </>
                  ) : (
                    t("community.pausedSync")
                  )}
                </p>
              </div>
              <div className={styles.line}>
                <div className={styles.row}>
                  <span className={styles.meta}>
                    {t("community.lastSync")} ·{" "}
                    {status.last_success_at
                      ? new Date(status.last_success_at * 1000).toLocaleString()
                      : t("community.neverSynced")}
                  </span>
                  <Button
                    icon={<RefreshCw size={16} />}
                    loading={busy === "sync"}
                    disabled={!!busy || locked || !status.sync_enabled}
                    onClick={() =>
                      void run("sync", async () => {
                        await communityConnectionApi.sync();
                        notifyInboxChanged();
                      })
                    }
                  >
                    {t("community.syncNow")}
                  </Button>
                </div>
                {feedback("sync")}
                {status.last_error && failure?.target !== "sync" && (
                  <Alert
                    type="warning"
                    showIcon
                    message={t(communityErrorKey(status.last_error))}
                  />
                )}
              </div>
              <div className={styles.line}>
                <strong>{t("community.typesTitle")}</strong>
                <p>{t("community.typesDescription")}</p>
                {kinds.map((kind) => {
                  const label = t(`community.messageTypes.${kind}`);
                  return (
                    <div className={styles.type} key={kind}>
                      <span>{label}</span>
                      {preference(kind, label, selected.includes(kind))}
                    </div>
                  );
                })}
              </div>
            </section>
          </>
        )}
      </div>
    </div>
  );
}
