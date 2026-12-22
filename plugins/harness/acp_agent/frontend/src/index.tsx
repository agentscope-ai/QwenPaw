import { getHost, type HarnessSettingsProps } from "@qwenpaw/plugin-sdk";
import { Plus, Terminal, Pencil, Trash2, Plug } from "lucide-react";

const host = getHost().host;
const React = host.React;
const { Alert, Button, Input, Modal, Space, Typography } = host.antd;

type Instance = { id: string; name: string; command: string; args: string[] };
type Draft = Omit<Instance, "args"> & { args: string };
const initial: Draft = { id: "", name: "", command: "", args: "" };

function newId() {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return (
    "acp-" + Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("")
  );
}

export function Settings({ value, saveInstances }: HarnessSettingsProps) {
  const zh = host.useLocale().startsWith("zh");
  const t = (cn: string, en: string) => (zh ? cn : en);
  const rows = (value.instances ?? []) as Instance[];
  const [draft, setDraft] = React.useState<Draft>();
  const [remove, setRemove] = React.useState<Instance>();
  const [busy, setBusy] = React.useState("");
  const [error, setError] = React.useState("");
  const [probe, setProbe] = React.useState<{ id: string; error?: string }>();
  const add = t("添加 ACP Harness", "Add ACP Harness");
  const edit = t("编辑", "Edit");
  const del = t("删除", "Delete");
  const cancel = t("取消", "Cancel");
  const errors: Record<string, string> = {
    executable_missing: t(
      "找不到可执行文件，请检查命令或填写绝对路径。",
      "Executable not found. Check the command or use an absolute path.",
    ),
    authentication_required: t(
      "已连接 ACP，程序要求登录。请在运行 QwenPaw 的设备上登录该程序后重试。",
      "ACP connected. Sign in to this CLI on the device running QwenPaw and try again.",
    ),
    mcp_unavailable: t(
      "请先安装并启用 QwenPaw 的 MCP 插件。",
      "Install and enable QwenPaw’s MCP plugin first.",
    ),
    connection_timeout: t(
      "ACP 握手超时，请检查启动参数。",
      "ACP handshake timed out. Check the arguments.",
    ),
    connection_failed: t(
      "无法建立 ACP 会话，请检查启动参数和本机登录状态。",
      "Could not open an ACP session. Check the arguments and CLI sign-in.",
    ),
  };
  async function check(row: Instance) {
    setBusy(row.id);
    setProbe(undefined);
    try {
      const response = await host.fetch("/harnesses/" + row.id + "/status", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ settings: { check_connection: true } }),
      });
      if (!response.ok) throw new Error();
      const result = await response.json();
      setProbe({
        id: row.id,
        error:
          result.error || (!result.installed ? "connection_failed" : undefined),
      });
    } catch {
      setProbe({ id: row.id, error: "connection_failed" });
    } finally {
      setBusy("");
    }
  }
  async function save() {
    if (!saveInstances || busy) return;
    let next: Instance[];
    if (remove) {
      next = rows.filter((row) => row.id !== remove.id);
    } else if (draft) {
      const name = draft.name.trim();
      const command = draft.command.trim();
      if (!name || !command)
        return setError(t("请填写名称和命令。", "Enter a name and command."));
      if (
        rows.some(
          (row) =>
            row.id !== draft.id &&
            row.name.toLowerCase() === name.toLowerCase(),
        )
      )
        return setError(
          t("请使用不同的显示名称。", "Choose a unique display name."),
        );
      const item: Instance = {
        id: draft.id || newId(),
        name,
        command,
        args: draft.args
          .split("\n")
          .map((line) => line.trim())
          .filter(Boolean),
      };
      next = draft.id
        ? rows.map((row) => (row.id === draft.id ? item : row))
        : [...rows, item];
    } else return;
    setBusy("saving");
    try {
      await saveInstances(next);
      setDraft(undefined);
      setRemove(undefined);
      setProbe(undefined);
    } catch (cause) {
      setError(
        cause instanceof Error
          ? cause.message
          : t("保存失败，请重试。", "Save failed. Try again."),
      );
    } finally {
      setBusy("");
    }
  }
  const nameId = React.useId();
  const commandId = React.useId();
  const argsId = React.useId();
  return (
    <div style={{ display: "grid", gap: 16, minWidth: 0 }}>
      <Typography.Text type="secondary">
        {t(
          "每个实例都会出现在聊天的 Harness 列表中。请先在运行 QwenPaw 的设备上安装并登录相应程序。",
          "Each instance appears in the chat Harness picker. Install and sign in to its CLI on the device running QwenPaw first.",
        )}
      </Typography.Text>
      <div>
        <Button
          type="primary"
          disabled={!!busy}
          icon={<Plus size={16} />}
          onClick={() => {
            setError("");
            setDraft(initial);
          }}
        >
          {add}
        </Button>
      </div>
      {rows.map((row) => (
        <div
          key={row.id}
          style={{
            border: "1px solid var(--ant-color-border-secondary, #8884)",
            borderRadius: 10,
            padding: 14,
            display: "grid",
            gap: 8,
            minWidth: 0,
          }}
        >
          <Space>
            <Terminal size={16} />
            <strong style={{ overflowWrap: "anywhere" }}>{row.name}</strong>
          </Space>
          <Typography.Text
            type="secondary"
            style={{ overflowWrap: "anywhere" }}
          >
            {row.command}
          </Typography.Text>
          <Space wrap size={4}>
            <Button
              size="small"
              type="text"
              icon={<Plug size={14} />}
              loading={busy === row.id}
              disabled={!!busy}
              onClick={() => void check(row)}
            >
              {t("检测连接", "Test connection")}
            </Button>
            <Button
              size="small"
              type="text"
              icon={<Pencil size={14} />}
              disabled={!!busy}
              onClick={() => {
                setError("");
                setDraft({ ...row, args: row.args.join("\n") });
              }}
            >
              {edit}
            </Button>
            <Button
              size="small"
              type="text"
              danger
              icon={<Trash2 size={14} />}
              disabled={!!busy}
              onClick={() => {
                setError("");
                setRemove(row);
              }}
            >
              {del}
            </Button>
          </Space>
          {probe?.id === row.id && (
            <Alert
              showIcon
              type={probe.error ? "error" : "success"}
              message={
                probe.error
                  ? errors[probe.error] ?? errors.connection_failed
                  : t(
                      "ACP 会话已建立并关闭，未发送消息。",
                      "Opened and closed an ACP session without sending a message.",
                    )
              }
            />
          )}
        </div>
      ))}
      {(draft || remove) && (
        <Modal
          open
          title={
            remove
              ? del + " · " + remove.name
              : draft?.id
              ? edit + " ACP Harness"
              : add
          }
          okText={remove ? del : t("保存", "Save")}
          cancelText={cancel}
          okButtonProps={{ danger: !!remove }}
          confirmLoading={busy === "saving"}
          onOk={save}
          onCancel={() => {
            if (!busy) {
              setDraft(undefined);
              setRemove(undefined);
            }
          }}
        >
          {remove && (
            <p>
              {t(
                "已使用它的聊天会保留记录，需要选择其他 Harness 才能继续。",
                "Chats keep their history. Select another Harness to continue using them.",
              )}
            </p>
          )}
          {draft && (
            <div style={{ display: "grid", gap: 10 }}>
              <label htmlFor={nameId}>{t("显示名称", "Display name")}</label>
              <Input
                id={nameId}
                maxLength={64}
                value={draft.name}
                placeholder="OpenCode"
                onChange={(e: React.ChangeEvent<HTMLInputElement>) =>
                  setDraft({ ...draft, name: e.target.value })
                }
              />
              <label htmlFor={commandId}>
                {t("可执行文件或命令", "Executable or command")}
              </label>
              <Input
                id={commandId}
                value={draft.command}
                placeholder="opencode"
                onChange={(e: React.ChangeEvent<HTMLInputElement>) =>
                  setDraft({ ...draft, command: e.target.value })
                }
              />
              <label htmlFor={argsId}>
                {t(
                  "启动参数（可选，每行一个）",
                  "Arguments (optional, one per line)",
                )}
              </label>
              <Input.TextArea
                id={argsId}
                value={draft.args}
                placeholder="acp"
                autoSize={{ minRows: 2, maxRows: 8 }}
                onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) =>
                  setDraft({ ...draft, args: e.target.value })
                }
              />
              <Typography.Text type="secondary">
                {t(
                  "仅使用可信的本地程序。检测连接、选择权限和发送消息都会启动该命令。请勿在参数中填写密钥。",
                  "Use trusted local programs only. Testing, choosing permissions and sending messages start the command. Keep secrets out of arguments.",
                )}
              </Typography.Text>
              {draft.id && (
                <Typography.Text type="secondary">
                  {t(
                    "更改会应用到已选择此实例的聊天。接入其他程序请新增实例。",
                    "Changes affect chats using this instance. Add a new instance for another program.",
                  )}
                </Typography.Text>
              )}
            </div>
          )}
          {error && <Alert type="error" showIcon message={error} />}
        </Modal>
      )}
    </div>
  );
}

getHost().harnesses.register("qwenpaw-harness-acp", {
  backendId: "acp",
  SettingsComponent: Settings,
});
