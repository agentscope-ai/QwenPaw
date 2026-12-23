import { useCallback, useEffect, useRef, useState } from "react";
import { Alert, Button, Popconfirm, QRCode, Tooltip } from "antd";
import {
  Check,
  CircleAlert,
  CircleHelp,
  LogIn,
  LogOut,
  RefreshCw,
  Smartphone,
  UserRound,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import { ApiError } from "../../api/request";
import { useAppMessage } from "../../hooks/useAppMessage";
import { SharedModal } from "../../components/interaction/SharedModal";
import {
  platformAccessApi,
  type MobileLogin,
  type MobileLoginStatus,
  type PlatformConnection,
} from "./api";
import { BoundNodes } from "./BoundNodes";
import { usePlatformAccess } from "./store";
import styles from "./platformAccess.module.less";
import { accessMode } from "./mode";
import { WorkspaceSwitcher } from "../platform-web/WorkspaceSwitcher";
import {
  openExternalAuthorization,
  reserveExternalPopup,
} from "../../utils/openExternalLink";

function failure(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function mobileReady(connection: PlatformConnection | null): boolean {
  return !!(
    connection?.logged_in &&
    (accessMode === "hosted" ? connection.deployment_id : connection.node_id)
  );
}

export function PlatformAccount({
  className,
  onSelect,
}: {
  className: string;
  onSelect: () => void;
}) {
  const { t } = useTranslation();
  const { connection, open } = usePlatformAccess();
  if (accessMode === "platform-web")
    return <WorkspaceSwitcher className={className} />;
  const label = connection?.logged_in
    ? connection.account_name
    : t(
        accessMode === "hosted"
          ? "platformAccess.account"
          : "platformAccess.signIn",
      );
  return (
    <button
      id="platform-account"
      type="button"
      className={className}
      aria-label={t("platformAccess.account")}
      onClick={() => {
        onSelect();
        open("account");
      }}
    >
      {connection?.logged_in ? <UserRound size={18} /> : <LogIn size={18} />}
      <span>{label}</span>
    </button>
  );
}

export function PlatformMobileButton() {
  const { t } = useTranslation();
  const open = usePlatformAccess((state) => state.open);
  if (accessMode === "platform-web") return <WorkspaceSwitcher />;
  return (
    <>
      <Tooltip title={t("platformAccess.addToPhone")}>
        <Button
          type="text"
          icon={<Smartphone size={18} />}
          aria-label={t("platformAccess.addToPhone")}
          className={styles.mobileButton}
          onClick={() => open("mobile")}
        />
      </Tooltip>
      <PlatformAccessDialog />
    </>
  );
}

function PlatformAccessDialog() {
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const { panel, open, connection, refresh, localAccount } =
    usePlatformAccess();
  const isHostedConsole = accessMode === "hosted";
  const recoveryRequired = connection?.status === "recovery_required";
  const canDisconnect = recoveryRequired || !!connection?.node_id;
  const ready = mobileReady(connection);
  const [ticket, setTicket] = useState<MobileLogin | null>(null);
  const [status, setStatus] = useState<MobileLoginStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [expired, setExpired] = useState(false);
  const generation = useRef(0);
  const acting = useRef(false);
  const action = async (operation: () => Promise<unknown>) => {
    if (acting.current) return;
    acting.current = true;
    setBusy(true);
    setError("");
    try {
      await operation();
    } catch (error) {
      setError(failure(error));
    } finally {
      acting.current = false;
      setBusy(false);
      await refresh().catch(() => {});
    }
  };
  const generate = useCallback(async () => {
    const current = ++generation.current;
    const latest = await refresh();
    if (current !== generation.current || !mobileReady(latest)) return;
    const next = await platformAccessApi.mobile();
    if (current !== generation.current) {
      void platformAccessApi.cancel(next.request_id).catch(() => {});
      return;
    }
    setStatus(null);
    setExpired(false);
    setTicket(next);
  }, [refresh]);
  useEffect(() => {
    if (!panel) return;
    let cancelled = false;
    setError("");
    setTicket(null);
    setStatus(null);
    setExpired(false);
    setBusy(true);
    const load = panel === "mobile" && ready ? generate() : refresh();
    void load
      .catch((error) => {
        if (!cancelled) {
          setError(failure(error));
          void refresh().catch(() => {});
        }
      })
      .finally(() => {
        if (!cancelled) setBusy(false);
      });
    return () => {
      cancelled = true;
      generation.current += 1;
    };
  }, [panel, ready, generate, refresh]);
  useEffect(() => {
    const pending = connection?.status === "authorization_pending";
    if (!panel || (!pending && !connection?.node_id)) return;
    const timer = window.setInterval(
      () => {
        void refresh().catch(() => {});
      },
      pending ? 2000 : 5000,
    );
    return () => window.clearInterval(timer);
  }, [panel, connection?.status, connection?.node_id, refresh]);
  useEffect(() => {
    if (!ticket || panel !== "mobile") return;
    let active = true;
    let finished = false;
    let exchanged = false;
    let polling = false;
    const expire = () => {
      if (!active || exchanged) return;
      finished = true;
      setError("");
      setExpired(true);
    };
    const timer = window.setInterval(() => {
      if (polling || finished) return;
      polling = true;
      void platformAccessApi
        .mobileStatus(ticket.request_id)
        .then((value) => {
          if (!active || (finished && value.status !== "exchanged")) return;
          setStatus(value);
          exchanged = value.status === "exchanged";
          finished = exchanged;
        })
        .catch((error) => {
          if (!active || finished) return;
          if (error instanceof ApiError && error.status === 410) {
            window.clearTimeout(expiry);
            expire();
            return;
          }
          setError(failure(error));
          void refresh().catch(() => {});
          finished = true;
        })
        .finally(() => {
          polling = false;
        });
    }, 1500);
    const expiry = window.setTimeout(
      expire,
      Math.max(0, ticket.expires_at * 1000 - Date.now()),
    );
    return () => {
      active = false;
      window.clearInterval(timer);
      window.clearTimeout(expiry);
      if (!exchanged)
        void platformAccessApi.cancel(ticket.request_id).catch(() => {});
    };
  }, [ticket, panel, refresh]);

  const login = () =>
    action(async () => {
      const popup = reserveExternalPopup(
        "qwenpaw-platform",
        "popup,width=760,height=760",
        t("platformAccess.popupBlocked"),
      );
      try {
        const value = await platformAccessApi.login(
          localAccount
            ? `${window.location.hostname} · ${localAccount}`
            : window.location.hostname,
        );
        if (value.authorization_url) {
          await openExternalAuthorization(value.authorization_url, popup);
        }
        await refresh();
      } catch (error) {
        popup?.close();
        throw error;
      }
    });

  const bindings = panel &&
    !isHostedConsole &&
    !recoveryRequired &&
    connection?.logged_in &&
    connection.status !== "authorization_pending" && (
      <BoundNodes
        key={`${connection.account_id}/${connection.node_id}`}
        currentId={connection.node_id}
        pendingId={connection.pending_node_id}
        busy={busy}
        action={action}
      />
    );
  const complete = status?.status === "exchanged";
  return (
    <SharedModal
      open={panel !== null}
      onCancel={() => open(null)}
      className={styles.mobileModal}
      footer={null}
      title={t(
        panel === "account"
          ? "platformAccess.account"
          : "platformAccess.addToPhone",
      )}
      width={464}
    >
      <div className={styles.content}>
        <Tooltip
          title={
            <>
              {panel === "mobile" && <p>{t("platformAccess.mobileHelp")}</p>}
              {!isHostedConsole && t("platformAccess.quotaHelp")}
            </>
          }
          placement="bottom"
          trigger={["hover", "focus", "click"]}
        >
          <Button
            type="text"
            className={styles.helpButton}
            icon={<CircleHelp size={18} aria-hidden />}
            aria-label={t(
              panel === "mobile"
                ? "platformAccess.qrDetails"
                : "platformAccess.boundNodes",
            )}
          />
        </Tooltip>
        {error && (
          <Alert
            type="error"
            message={
              isHostedConsole && !ready
                ? t("platformAccess.reopenHosted")
                : error
            }
          />
        )}
        {recoveryRequired && (
          <Alert type="warning" message={t("platformAccess.bindingExpired")} />
        )}
        {connection?.transport_error && (
          <Alert
            type="warning"
            message={t(
              `platformAccess.errors.${connection.transport_error.reason}`,
            )}
            description={new Date(
              connection.transport_error.occurred_at * 1000,
            ).toLocaleString()}
          />
        )}
        {connection?.transport_status === "reconnecting" && (
          <Button
            loading={busy}
            onClick={() => action(platformAccessApi.reconnect)}
          >
            {t("platformAccess.reconnect")}
          </Button>
        )}
        {isHostedConsole && !ready ? (
          <Button
            type="primary"
            icon={<RefreshCw size={16} />}
            loading={busy}
            onClick={() => action(refresh)}
            block
          >
            {t("platformAccess.recheck")}
          </Button>
        ) : panel === "account" || !ready ? (
          <>
            {localAccount && (
              <div className={styles.identity}>
                <span>{t("platformAccess.localIdentity")}</span>
                <strong>{localAccount}</strong>
              </div>
            )}
            <div className={styles.accountRow}>
              <span className={styles.avatar}>
                <UserRound size={20} strokeWidth={1.75} aria-hidden />
              </span>
              <div>
                <span>{t("platformAccess.account")}</span>
                <strong>
                  {connection?.account_name || t("platformAccess.notSignedIn")}
                </strong>
              </div>
              {connection?.logged_in && (
                <Tooltip
                  title={t("platformAccess.signOut")}
                  trigger={["hover", "focus"]}
                >
                  <Button
                    type="text"
                    className={styles.signOut}
                    icon={<LogOut size={16} />}
                    aria-label={t("platformAccess.signOut")}
                    disabled={busy}
                    onClick={() => action(platformAccessApi.logout)}
                  />
                </Tooltip>
              )}
            </div>
            {connection?.node_id && (
              <div className={styles.identity}>
                <span>{t("platformAccess.connection")}</span>
                <strong>
                  {t(
                    `platformAccess.${
                      connection.transport_status === "stopped"
                        ? "offline"
                        : connection.transport_status
                    }`,
                  )}
                </strong>
              </div>
            )}
            {bindings}
            {recoveryRequired ? null : !connection?.logged_in ? (
              <Button type="primary" loading={busy} onClick={login} block>
                {t(
                  connection?.account_name
                    ? "platformAccess.signInAgain"
                    : "platformAccess.signIn",
                )}
              </Button>
            ) : connection.node_id ? (
              <Button type="primary" onClick={() => open("mobile")} block>
                {t("platformAccess.addToPhone")}
              </Button>
            ) : null}
            {canDisconnect && (
              <Popconfirm
                title={t("platformAccess.disconnectConfirm")}
                onConfirm={() =>
                  action(async () => {
                    const result = await platformAccessApi.disconnect();
                    if (!result.remote_cleanup_confirmed)
                      message.warning(
                        t("platformAccess.remoteCleanupUnconfirmed"),
                      );
                  })
                }
              >
                <Button type="text" danger loading={busy}>
                  {t("platformAccess.disconnectThis")}
                </Button>
              </Popconfirm>
            )}
            {connection?.status === "authorization_pending" && (
              <p role="status">{t("platformAccess.waitingLogin")}</p>
            )}
          </>
        ) : complete ? (
          <div className={styles.completed} role="status">
            <Check size={32} />
            <strong>{t("platformAccess.phoneConnected")}</strong>
            <p>{t("platformAccess.installOnPhone")}</p>
          </div>
        ) : (
          <>
            <div className={styles.qr} aria-busy={busy}>
              {ticket && !expired && !status?.verification_code ? (
                <QRCode
                  value={ticket.url}
                  size={224}
                  bordered={false}
                  errorLevel="M"
                />
              ) : status?.verification_code && !expired ? (
                <div className={styles.verification}>
                  <Smartphone size={28} />
                  <strong>{status.verification_code}</strong>
                  <span>{status.device_name}</span>
                </div>
              ) : (
                <Smartphone size={40} />
              )}
            </div>
            <strong className={styles.accountName}>
              {connection?.account_name}
            </strong>
            {expired ? (
              <Alert
                type="error"
                showIcon
                icon={<CircleAlert size={16} aria-hidden />}
                message={t("platformAccess.expired")}
                action={
                  <Button
                    type="text"
                    loading={busy}
                    onClick={() => action(generate)}
                  >
                    {t("platformAccess.refreshQr")}
                  </Button>
                }
              />
            ) : (
              <>
                {!isHostedConsole &&
                  connection?.transport_status !== "online" && (
                    <Alert
                      type="error"
                      showIcon
                      icon={<CircleAlert size={16} aria-hidden />}
                      message={t("platformAccess.nodeOffline")}
                      description={t("platformAccess.offlineHint")}
                    />
                  )}
                {status?.verification_code && (
                  <p className={styles.hint}>
                    {t("platformAccess.verifyPhone")}
                  </p>
                )}
              </>
            )}
            {!expired && status?.status === "claimed" && ticket && (
              <Button
                type="primary"
                loading={busy}
                onClick={() =>
                  action(() =>
                    platformAccessApi.approve(
                      ticket.request_id,
                      status.verification_code!,
                    ),
                  )
                }
                block
              >
                {t("platformAccess.confirmPhone")}
              </Button>
            )}
            {!expired && (error || !ticket) && (
              <Button
                icon={<RefreshCw size={16} />}
                loading={busy}
                onClick={() => action(generate)}
                block
              >
                {t("platformAccess.refreshQr")}
              </Button>
            )}
          </>
        )}
        {panel === "mobile" && ready && bindings}
      </div>
    </SharedModal>
  );
}
