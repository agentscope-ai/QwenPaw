import { useEffect, useMemo, useRef, useState } from "react";
import {
  Alert,
  AutoComplete,
  Button,
  Checkbox,
  Empty,
  Form,
  Input,
  InputNumber,
  Modal,
  Space,
  Spin,
  Tag,
} from "antd";
import { useTranslation } from "react-i18next";
import {
  remoteAgentsApi,
  type RemoteAgentCandidate,
  type RemoteAgentsCapability,
  type RemoteService,
} from "@/api/modules/remoteAgents";
import type { AgentSummary } from "@/api/types/agents";
import { remoteErrorText } from "../../../../features/remote-agents/remoteErrors";

interface Props {
  open: boolean;
  capability: RemoteAgentsCapability | null;
  /** Host and port to reconnect, e.g. after the remote login expired. */
  prefill?: { host: string; port: number } | null;
  agents: AgentSummary[];
  onClose: () => void;
  onAdded: () => Promise<void> | void;
}

type Step = "host" | "login" | "agents";

/** Choose an SSH host, sign in when needed, then pick agents to add. */
export function RemoteAgentConnectModal({
  open,
  capability,
  prefill,
  agents,
  onClose,
  onAdded,
}: Props) {
  const { t } = useTranslation();
  const [step, setStep] = useState<Step>("host");
  const [hosts, setHosts] = useState<string[]>([]);
  const [host, setHost] = useState("");
  const [port, setPort] = useState(8088);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [service, setService] = useState<RemoteService | null>(null);
  const [candidates, setCandidates] = useState<RemoteAgentCandidate[]>([]);
  const [checked, setChecked] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const visit = useRef(0);
  const connectingService = useRef<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setStep("host");
    setBusy(false);
    setService(null);
    setCandidates([]);
    setChecked([]);
    setPassword("");
    setError(null);
    setHost(prefill?.host ?? "");
    setPort(prefill?.port ?? 8088);
    remoteAgentsApi
      .sshHosts()
      .then((result) => setHosts(result.hosts))
      .catch(() => setHosts([]));
    return () => {
      visit.current += 1;
      if (connectingService.current) {
        void remoteAgentsApi
          .releaseService(connectingService.current)
          .catch(() => {});
        connectingService.current = null;
      }
    };
  }, [open, prefill]);

  const added = useMemo(
    () =>
      new Set(
        agents.flatMap((agent) =>
          service && agent.remote?.service_id === service.id
            ? [agent.remote.agent_id]
            : [],
        ),
      ),
    [agents, service],
  );

  const showError = (value: unknown) => setError(remoteErrorText(value, t));

  const advance = async (next: RemoteService, current: () => boolean) => {
    if (!current()) {
      void remoteAgentsApi.releaseService(next.id).catch(() => {});
      return;
    }
    connectingService.current = next.id;
    setService(next);
    if (next.state === "login_required") {
      setStep("login");
      return;
    }
    if (next.state !== "ready") {
      setError(
        remoteErrorText(
          { code: next.error_code, message: next.error_message },
          t,
        ),
      );
      return;
    }
    const result = await remoteAgentsApi.listRemoteAgents(next.id);
    if (!current()) return;
    setCandidates(result.agents);
    setChecked([]);
    setStep("agents");
  };

  const run = async (action: (current: () => boolean) => Promise<void>) => {
    const started = visit.current;
    const current = () => started === visit.current;
    setBusy(true);
    setError(null);
    try {
      await action(current);
    } catch (value) {
      if (current()) showError(value);
    } finally {
      if (current()) setBusy(false);
    }
  };

  const connect = () =>
    run(async (current) => {
      const next = await remoteAgentsApi.connect(host.trim(), port);
      if (service && service.id !== next.id) {
        void remoteAgentsApi.releaseService(service.id).catch(() => {});
      }
      await advance(next, current);
    });

  const login = () =>
    run(async (current) => {
      if (!service) return;
      const next = await remoteAgentsApi.login(service.id, username, password);
      if (current()) setPassword("");
      await advance(next, current);
    });

  const addSelected = () =>
    run(async (current) => {
      if (!service) return;
      const chosen = candidates.filter((item) => checked.includes(item.id));
      await remoteAgentsApi.addAgents(
        service.id,
        chosen.map((item) => ({ id: item.id, name: item.name })),
      );
      await onAdded();
      if (current()) {
        connectingService.current = null;
        onClose();
      }
    });

  const footer =
    step === "host" ? (
      <Button
        type="primary"
        loading={busy}
        disabled={!host.trim()}
        onClick={() => void connect()}
      >
        {t("remoteAgents.connectAction")}
      </Button>
    ) : step === "login" ? (
      <Button
        type="primary"
        loading={busy}
        disabled={!username || !password}
        onClick={() => void login()}
      >
        {t("remoteAgents.login")}
      </Button>
    ) : (
      <Button
        type="primary"
        loading={busy}
        disabled={!checked.length}
        onClick={() => void addSelected()}
      >
        {t("remoteAgents.addSelected")}
      </Button>
    );

  return (
    <Modal
      open={open}
      title={t("remoteAgents.connectTitle")}
      onCancel={onClose}
      footer={footer}
      destroyOnHidden
    >
      <Space direction="vertical" style={{ width: "100%" }}>
        {capability?.origin && (
          <Alert
            type="info"
            showIcon
            message={t("remoteAgents.origin", capability.origin)}
          />
        )}
        {error && <Alert type="error" showIcon message={error} />}
        {step === "host" && (
          <Form layout="vertical" onFinish={() => void connect()}>
            <Form.Item label={t("remoteAgents.host")} required>
              <AutoComplete
                value={host}
                options={hosts.map((value) => ({ value }))}
                onChange={setHost}
                placeholder={t("remoteAgents.hostPlaceholder")}
                aria-label={t("remoteAgents.host")}
              />
            </Form.Item>
            <Form.Item label={t("remoteAgents.port")}>
              <InputNumber
                min={1}
                max={65535}
                value={port}
                onChange={(value) => setPort(Number(value) || 8088)}
                aria-label={t("remoteAgents.port")}
              />
            </Form.Item>
          </Form>
        )}
        {step === "login" && (
          <Form layout="vertical" onFinish={() => void login()}>
            <Alert type="warning" message={t("remoteAgents.loginHint")} />
            <Form.Item label={t("remoteAgents.username")}>
              <Input
                value={username}
                autoComplete="off"
                onChange={(event) => setUsername(event.target.value)}
              />
            </Form.Item>
            <Form.Item label={t("remoteAgents.password")}>
              <Input.Password
                value={password}
                autoComplete="off"
                onChange={(event) => setPassword(event.target.value)}
              />
            </Form.Item>
          </Form>
        )}
        {step === "agents" && (
          <Spin spinning={busy}>
            <p>{t("remoteAgents.chooseAgents")}</p>
            {candidates.length ? (
              <Checkbox.Group
                value={checked}
                onChange={(values) => setChecked(values as string[])}
                style={{ display: "flex", flexDirection: "column", gap: 8 }}
              >
                {candidates.map((item) => (
                  <Checkbox
                    key={item.id}
                    value={item.id}
                    disabled={!item.enabled || added.has(item.id)}
                  >
                    {item.name} <code>{item.id}</code>{" "}
                    {!item.enabled && <Tag>{t("agent.disabled")}</Tag>}
                    {added.has(item.id) && (
                      <Tag>{t("remoteAgents.alreadyAdded")}</Tag>
                    )}
                  </Checkbox>
                ))}
              </Checkbox.Group>
            ) : (
              <Empty description={t("remoteAgents.noAgents")} />
            )}
          </Spin>
        )}
      </Space>
    </Modal>
  );
}
