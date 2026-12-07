import { AgentGallery } from "./components/AgentGallery";
import { useEffect, useState, useRef } from "react";
import { Button, Form } from "antd";
import { useAppMessage } from "../../../hooks/useAppMessage";
import { Globe, Plus as PlusOutlined } from "lucide-react";
import { useTranslation } from "react-i18next";
import { agentsApi } from "../../../api/modules/agents";
import type { AgentSummary, CopyAgentRequest } from "../../../api/types/agents";
import { useAgentStore } from "../../../stores/agentStore";
import { useAgents } from "./useAgents";
import { AgentModal, CopyAgentModal } from "./components";
import { MAIL_DOMAIN_WHITELIST } from "./components/mailDomains";
import { PageHeader } from "@/components/PageHeader";
import { MCPFeatureStatus } from "@/components/MCPFeatureStatus";
import { reorderAgents } from "./reorder";
import { isRemoteAgentKey } from "../../../features/remote-agents/agentKey";
import { RemoteAgentConnectModal } from "./components/RemoteAgentConnectModal";
import { remoteErrorText } from "../../../features/remote-agents/remoteErrors";
import {
  remoteAgentsApi,
  type RemoteAgentsCapability,
} from "../../../api/modules/remoteAgents";
import styles from "./index.module.less";

export default function AgentsPage() {
  const { t, i18n } = useTranslation();
  const {
    agents,
    loading,
    deleteAgent,
    toggleAgent,
    pinAgent,
    loadAgents,
    setAgents,
  } = useAgents();
  const { selectedAgent, setSelectedAgent } = useAgentStore();
  const [modalVisible, setModalVisible] = useState(false);
  const [mcpCheck, setMcpCheck] = useState<{
    id: string;
    revision: number;
  } | null>(null);
  const [editingAgent, setEditingAgent] = useState<AgentSummary | null>(null);
  const [copyModalVisible, setCopyModalVisible] = useState(false);
  const [copyingAgent, setCopyingAgent] = useState<AgentSummary | null>(null);
  const [copying, setCopying] = useState(false);
  const orderQueue = useRef<string[] | null>(null);
  const orderSaving = useRef(false);
  const [form] = Form.useForm();
  const [selectedSkills, setSelectedSkills] = useState<string[]>([]);
  const { message } = useAppMessage();
  const [remoteCapability, setRemoteCapability] =
    useState<RemoteAgentsCapability | null>(null);
  const [remoteModalOpen, setRemoteModalOpen] = useState(false);
  const [remotePrefill, setRemotePrefill] = useState<{
    host: string;
    port: number;
  } | null>(null);

  useEffect(() => {
    // The backend decides whether this caller may use its SSH identity.
    remoteAgentsApi
      .capability()
      .then(setRemoteCapability)
      .catch(() => setRemoteCapability(null));
  }, []);

  const handleRemoveRemote = async (agent: AgentSummary) => {
    if (!agent.remote) return;
    try {
      await remoteAgentsApi.removeAgent(
        agent.remote.service_id,
        agent.remote.agent_id,
      );
      if (selectedAgent === agent.id) setSelectedAgent("default");
      message.success(t("remoteAgents.removed"));
    } catch (error) {
      message.error(remoteErrorText(error, t));
    } finally {
      await loadAgents();
    }
  };

  const handleReconnectRemote = async (agent: AgentSummary) => {
    if (!agent.remote) return;
    try {
      const service = await remoteAgentsApi.reconnect(agent.remote.service_id);
      if (service.state === "login_required") {
        // Sign in again through the same dialog, scoped to this service.
        setRemotePrefill({ host: service.host, port: service.port });
        setRemoteModalOpen(true);
      } else if (service.state !== "ready") {
        message.warning(
          remoteErrorText(
            { code: service.error_code, message: service.error_message },
            t,
          ),
        );
      }
    } catch (error) {
      message.error(remoteErrorText(error, t));
    } finally {
      await loadAgents();
    }
  };

  const handleCreate = () => {
    setEditingAgent(null);
    form.resetFields();
    form.setFieldsValue({
      workspace_dir: "",
      mail_mode: "none",
      mail_credential: undefined,
      mail_push: undefined,
      backend: "qwenpaw",
    });
    setSelectedSkills([]);
    setModalVisible(true);
  };

  const handleEdit = async (agent: AgentSummary) => {
    try {
      setSelectedSkills([]);
      const config = await agentsApi.getAgent(agent.id);
      setEditingAgent(agent);
      const { mail, ...configRest } = config;
      form.setFieldsValue({
        ...configRest,
        mail_mode: mail
          ? mail.is_new_account
            ? "dedicated"
            : "personal"
          : "none",
        mail_credential: mail ? mail.credential : undefined,
        mail_push: mail?.push
          ? {
              mode: mail.push.mode ?? "off",
              // Legacy field "subject" is displayed and saved as
              // "content" (subject + body matching).
              rules: (mail.push.rules ?? []).map((rule) =>
                rule.field === "subject"
                  ? { ...rule, field: "content" as const }
                  : rule,
              ),
              poll_interval_seconds: mail.push.poll_interval_seconds,
              // Missing in legacy configs → backend defaults to false.
              access_control_enabled: mail.push.access_control_enabled ?? false,
            }
          : undefined,
      });
      setModalVisible(true);
    } catch (error) {
      console.error("Failed to load agent config:", error);
      message.error(t("agent.loadConfigFailed"));
    }
  };

  const handleDelete = async (agentId: string) => {
    try {
      await deleteAgent(agentId);

      if (selectedAgent === agentId) {
        setSelectedAgent("default");
        message.info(t("agent.switchedToDefault"));
      }
    } catch {
      message.error(t("agent.deleteFailed"));
    }
  };

  const handleOpenCopy = (agent: AgentSummary) => {
    setCopyingAgent(agent);
    setCopyModalVisible(true);
  };

  const handleCopy = async (body: CopyAgentRequest) => {
    if (!copyingAgent) {
      return;
    }

    setCopying(true);
    try {
      const result = await agentsApi.copyAgent(copyingAgent.id, body);
      // Copy is already committed; a read-only recovery check must not turn
      // a successful copy into an error or encourage a duplicate retry.
      void agentsApi
        .getAgent(result.id)
        .then((copied) => {
          if (copied.mail)
            setMcpCheck((previous) => ({
              id: result.id,
              revision: (previous?.revision ?? 0) + 1,
            }));
        })
        .catch(() => {});
      message.success(`${t("agent.copySuccess")} (ID: ${result.id})`);
      setCopyModalVisible(false);
      setCopyingAgent(null);
      await loadAgents();
    } catch (error: unknown) {
      console.error("Failed to copy agent:", error);
      message.error(
        error instanceof Error ? error.message : t("agent.copyFailed"),
      );
    } finally {
      setCopying(false);
    }
  };

  const handleToggle = async (agentId: string, currentEnabled: boolean) => {
    const newEnabled = !currentEnabled;
    try {
      await toggleAgent(agentId, newEnabled);

      if (!newEnabled && selectedAgent === agentId) {
        setSelectedAgent("default");
        message.info(t("agent.switchedToDefault"));
      }
    } catch {
      // Error already handled in hook
    }
  };

  const handlePin = async (agentId: string, currentPinned: boolean) => {
    try {
      await pinAgent(agentId, !currentPinned);
    } catch {
      // Error already handled in hook
    }
  };

  const handleSubmit = async () => {
    try {
      const values = await form.validateFields();
      const workspaceRaw = values.workspace_dir;
      const workspace_dir =
        typeof workspaceRaw === "string"
          ? workspaceRaw.trim() || undefined
          : workspaceRaw;

      const { mail_mode, mail_credential, mail_push, ...rest } = values;
      // 0.2.0: the rules editor UI is hidden, so `mail_push.rules` is no
      // longer a registered form field and won't appear in validateFields()
      // results. Read the form store directly to pass legacy rules through
      // unchanged (hidden-but-preserved policy).
      const storedMailPush = form.getFieldValue("mail_push") as
        | {
            mode?: string;
            rules?: Array<{
              field?: string;
              contains?: string;
              action?: string;
              param?: string;
            }>;
            poll_interval_seconds?: number;
            access_control_enabled?: boolean;
          }
        | undefined;
      const pushMode = mail_push?.mode ?? storedMailPush?.mode ?? "off";
      // Preserve existing rules as-is regardless of mode so editing an old
      // agent never wipes its rule config on the backend.
      const pushRules = (
        (mail_push?.rules ?? storedMailPush?.rules ?? []) as Array<{
          field?: string;
          contains?: string;
          action?: string;
          param?: string;
        }>
      ).map((rule) => ({
        // Never submit the legacy "subject" value.
        field: rule?.field === "subject" ? "content" : rule?.field || "from",
        contains: (rule?.contains ?? "").trim(),
        action: rule?.action || "notify",
        param: (rule?.param ?? "").trim(),
      }));
      const pollIntervalSeconds =
        mail_push?.poll_interval_seconds ??
        storedMailPush?.poll_interval_seconds;
      // Explicitly persist the access-control switch; access control is
      // opt-in, so a missing field falls back to disabled.
      const accessControlEnabled =
        mail_push?.access_control_enabled ??
        storedMailPush?.access_control_enabled ??
        false;
      const push =
        pushMode === "off" && pushRules.length === 0
          ? null
          : {
              mode: pushMode,
              rules: pushRules,
              ...(pollIntervalSeconds != null
                ? { poll_interval_seconds: pollIntervalSeconds }
                : {}),
              access_control_enabled: accessControlEnabled,
            };
      // Mail is only supported for the qwenpaw backend; never submit
      // mail config for third-party backends (the server rejects it).
      const mail =
        values.backend === "qwenpaw" &&
        (mail_mode === "personal" || mail_mode === "dedicated")
          ? {
              is_new_account: mail_mode === "dedicated",
              credential: {
                name: (mail_credential?.name ?? "").trim(),
                domain: mail_credential?.domain || "163.com",
                // Whitelisted domains must use an empty provider; custom
                // enterprise domains carry the selected provider.
                provider: MAIL_DOMAIN_WHITELIST.includes(
                  mail_credential?.domain || "163.com",
                )
                  ? ""
                  : mail_credential?.provider || "",
                auth_code: mail_credential?.auth_code || "",
              },
              ...(push ? { push } : {}),
            }
          : null;
      const payload = {
        ...rest,
        workspace_dir,
        mail,
      };

      let savedAgentId = editingAgent?.id;
      if (editingAgent) {
        await agentsApi.updateAgent(editingAgent.id, payload);
        message.success(t("agent.updateSuccess"));
      } else {
        const result = await agentsApi.createAgent({
          ...payload,
          language: i18n.language,
          skill_names: values.backend === "qwenpaw" ? selectedSkills : [],
        });
        savedAgentId = result.id;
        message.success(`${t("agent.createSuccess")} (ID: ${result.id})`);
      }

      setModalVisible(false);
      if (payload.mail && savedAgentId) {
        const id = savedAgentId;
        setMcpCheck((previous) => ({
          id,
          revision: (previous?.revision ?? 0) + 1,
        }));
      }
      await loadAgents();
    } catch (error: unknown) {
      console.error("Failed to save agent:", error);
      message.error(
        error instanceof Error ? error.message : t("agent.saveFailed"),
      );
    }
  };

  const handleReorder = async (activeId: string, overId: string) => {
    const current = useAgentStore.getState().agents;
    const next = reorderAgents(current, activeId, overId);
    if (next === current) return;
    setAgents(next);
    orderQueue.current = next.map((item) => item.id);
    if (orderSaving.current) return;
    orderSaving.current = true;
    let confirmed = current.map((item) => item.id);
    try {
      while (orderQueue.current) {
        const order = orderQueue.current;
        orderQueue.current = null;
        try {
          // Remote entries are not part of this service's agent order.
          await agentsApi.reorderAgents(
            order.filter((id) => !isRemoteAgentKey(id)),
          );
          confirmed = order;
        } catch (error) {
          console.error("Failed to reorder agents:", error);
          if (!orderQueue.current) {
            const latest = useAgentStore.getState().agents;
            const rank = new Map(confirmed.map((id, index) => [id, index]));
            setAgents(
              [...latest].sort(
                (a, b) =>
                  (rank.get(a.id) ?? confirmed.length) -
                  (rank.get(b.id) ?? confirmed.length),
              ),
            );
            message.error(t("agent.reorderFailed"));
          }
        }
      }
    } finally {
      orderSaving.current = false;
    }
  };

  return (
    <div className={styles.agentsPage}>
      {mcpCheck && (
        <MCPFeatureStatus
          key={`${mcpCheck.id}:${mcpCheck.revision}`}
          agentId={mcpCheck.id}
        />
      )}
      <PageHeader
        current={t("agent.agents")}
        extra={
          <div className={styles.headerRight}>
            {remoteCapability?.available && (
              <Button
                icon={<Globe size="1em" />}
                onClick={() => {
                  setRemotePrefill(null);
                  setRemoteModalOpen(true);
                }}
              >
                {t("remoteAgents.connect")}
              </Button>
            )}
            <Button
              type="primary"
              icon={<PlusOutlined size="1em" />}
              onClick={handleCreate}
            >
              {t("agent.create")}
            </Button>
          </div>
        }
      />

      <div className={styles.galleryContainer}>
        <AgentGallery
          agents={agents}
          loading={loading}
          reordering={false}
          onEdit={handleEdit}
          onCopy={handleOpenCopy}
          onDelete={handleDelete}
          onToggle={handleToggle}
          onPin={handlePin}
          onReorder={handleReorder}
          onRemoveRemote={(agent) => void handleRemoveRemote(agent)}
          onReconnectRemote={(agent) => void handleReconnectRemote(agent)}
        />
      </div>

      <AgentModal
        open={modalVisible}
        editingAgent={editingAgent}
        form={form}
        selectedSkills={selectedSkills}
        onSelectedSkillsChange={setSelectedSkills}
        onSave={handleSubmit}
        onCancel={() => setModalVisible(false)}
      />

      <RemoteAgentConnectModal
        open={remoteModalOpen}
        capability={remoteCapability}
        prefill={remotePrefill}
        agents={agents}
        onClose={() => setRemoteModalOpen(false)}
        onAdded={async () => {
          message.success(t("remoteAgents.added"));
          await loadAgents();
        }}
      />

      <CopyAgentModal
        open={copyModalVisible}
        sourceAgent={copyingAgent}
        confirmLoading={copying}
        onOk={handleCopy}
        onCancel={() => {
          setCopyModalVisible(false);
          setCopyingAgent(null);
        }}
      />
    </div>
  );
}
