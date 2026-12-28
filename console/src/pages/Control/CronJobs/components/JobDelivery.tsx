import { useId, useState } from "react";
import { useTranslation } from "react-i18next";
import { AutoComplete, Alert, Segmented } from "antd";
import { Button, Form, Input, Select, Switch } from "@agentscope-ai/design";
import InlineHelp from "@/components/InlineHelp";
import { ChevronDown } from "lucide-react";
import type { CronDispatchTargetItem } from "../../../../api/types";
import type { conversationOptions } from "./conversations";
import type { FormInstance } from "antd";

import { channelLabel, type EditorValues } from "./editorSummary";
import styles from "./Editor.module.less";

const options = (values: string[], selected?: string) =>
  Array.from(new Set([...values, selected ?? ""].filter(Boolean)))
    .sort()
    .map((value) => ({ label: value, value }));
const filter = (query: string, option?: { label?: unknown; value?: unknown }) =>
  [option?.label, option?.value].some((field) =>
    String(field ?? "")
      .toLowerCase()
      .includes(query.toLowerCase()),
  );

function ChannelInput({
  value = "",
  onChange,
  channels,
  id,
}: {
  value?: string;
  onChange?: (value: string) => void;
  channels: string[];
  id?: string;
}) {
  const { t } = useTranslation();
  const [typing, setTyping] = useState(false);
  return (
    <AutoComplete
      id={id}
      placeholder="console"
      suffixIcon={<ChevronDown size={14} aria-hidden />}
      value={typing ? value : channelLabel(value, t)}
      onFocus={() => setTyping(true)}
      onBlur={() => setTyping(false)}
      onChange={onChange}
      options={options(channels, value).map(({ value }) => ({
        value,
        label: channelLabel(value, t),
      }))}
      filterOption={(query, option) =>
        channels.includes(query) || filter(query, option)
      }
    />
  );
}

type Choices = ReturnType<typeof conversationOptions>;
interface Props {
  conversations: Choices;
  selected?: Choices[number];
  onSelect: () => void;
  targetInvalid: boolean;
  searchId?: string;
  form: FormInstance<EditorValues>;
  draft: EditorValues;
  targetItems: CronDispatchTargetItem[];
  targetChannels: string[];
  targetsLoading: boolean;
  targetsFailed?: boolean;
  onReloadTargets: () => Promise<void>;
  manual: boolean;
  setManual: (value: boolean) => void;
  touchInbox: () => void;
}
export function JobDelivery({
  conversations,
  selected,
  onSelect,
  targetInvalid,
  searchId,
  form,
  draft,
  targetItems,
  targetChannels,
  targetsLoading,
  targetsFailed,
  onReloadTargets,
  manual,
  setManual,

  touchInbox,
}: Props) {
  const { t } = useTranslation();
  const inboxHint = useId();
  const silentHint = useId();
  const { channel, target } = draft.dispatch ?? {};
  const user = target?.user_id,
    session = target?.session_id;
  const choices = targetItems.filter(
    (item) => !channel || item.channel === channel,
  );
  const matches = choices.filter((item) => !user || item.user_id === user);
  const loading = targetsLoading ? t("common.loading") : null;
  const agent = draft.task_type === "agent";
  const silent = agent && draft.dispatch?.silent;
  const methodTarget =
    (!manual && searchId?.startsWith("cronJobs.dispatchTarget")) ||
    (manual && searchId === "cronJobs.editor.recipient")
      ? searchId
      : "cronJobs.editor.method";
  const recipient = t(
    silent ? "cronJobs.editor.context" : "cronJobs.editor.recipient",
  );
  return (
    <>
      <Form.Item name={["dispatch", "type"]} hidden>
        <Input disabled />
      </Form.Item>
      <Form.Item
        name={["dispatch", "channel"]}
        data-settings-target="cronJobs.dispatchChannel"
        label={t("cronJobs.editor.channel")}
        className={styles.inline}
        rules={[
          {
            required: true,
            whitespace: true,
            message: t("cronJobs.pleaseInputChannel"),
          },
        ]}
      >
        <ChannelInput channels={targetChannels} />
      </Form.Item>
      {targetsFailed && (
        <Alert
          type="warning"
          message={t("cronJobs.readFailed")}
          action={
            <Button size="small" onClick={() => void onReloadTargets()}>
              {t("common.retry")}
            </Button>
          }
        />
      )}
      {!targetsFailed && !targetsLoading && !conversations.length && (
        <p data-settings-target={methodTarget} className={styles.hint}>
          {t("cronJobs.editor.noTargets")}
        </p>
      )}
      {(targetsLoading || conversations.length > 0) && (
        <Form.Item
          className={styles.inline}
          data-settings-target={methodTarget}
          label={t(
            silent ? "cronJobs.editor.specify" : "cronJobs.editor.method",
          )}
        >
          <Segmented
            block
            aria-label={t(
              silent ? "cronJobs.editor.specify" : "cronJobs.editor.method",
            )}
            value={manual ? "manual" : "pick"}
            onChange={(v) => setManual(v === "manual")}
            options={[
              { label: t("cronJobs.editor.pick"), value: "pick" },
              { label: t("cronJobs.editor.manual"), value: "manual" },
            ]}
          />
        </Form.Item>
      )}
      <div hidden={manual}>
        <Form.Item
          data-settings-target="cronJobs.editor.recipient"
          label={recipient}
          data-conversation=""
          className={styles.inline}
          validateStatus={targetInvalid && !manual ? "error" : undefined}
          help={
            targetInvalid && !manual ? t("cronJobs.editor.missing") : undefined
          }
        >
          <Select
            showSearch
            aria-label={recipient}
            loading={targetsLoading}
            placeholder={t("cronJobs.editor.find")}
            value={selected?.value ?? (user && session ? session : undefined)}
            options={conversations}
            filterOption={(query, option) =>
              !!option?.search.includes(query.trim().toLowerCase())
            }
            optionRender={({ data }) => (
              <span className={styles.conversation}>{data.label}</span>
            )}
            onChange={(key: string) => {
              const item = conversations.find((c) => c.value === key)?.item;
              if (!item) return;
              form.setFieldValue(
                ["dispatch", "target", "user_id"],
                item.user_id,
              );
              form.setFieldValue(
                ["dispatch", "target", "session_id"],
                item.session_id,
              );
              onSelect();
            }}
          />
        </Form.Item>
      </div>
      <div hidden={!manual}>
        <Form.Item
          className={styles.inline}
          name={["dispatch", "target", "user_id"]}
          data-settings-target="cronJobs.dispatchTargetUserId"
          label={t("cronJobs.dispatchTargetUserId")}
          rules={[
            {
              required: true,
              whitespace: true,
              message: t("cronJobs.pleaseInputUserId"),
            },
          ]}
        >
          <AutoComplete
            notFoundContent={loading}
            placeholder="user_01"
            options={options(choices.map((item) => item.user_id))}
            filterOption={filter}
          />
        </Form.Item>
        <Form.Item
          className={styles.inline}
          name={["dispatch", "target", "session_id"]}
          data-settings-target="cronJobs.dispatchTargetSessionId"
          label={t("cronJobs.dispatchTargetSessionId")}
          rules={[
            {
              required: true,
              whitespace: true,
              message: t("cronJobs.pleaseInputSessionId"),
            },
          ]}
        >
          <AutoComplete
            notFoundContent={loading}
            placeholder="session_01"
            options={options(matches.map((item) => item.session_id))}
            filterOption={filter}
          />
        </Form.Item>
      </div>

      <div hidden={!agent || silent}>
        <Form.Item
          data-settings-target="cronJobs.dispatchMode"
          name={["dispatch", "mode"]}
          label={t("cronJobs.dispatchMode")}
          className={styles.inline}
        >
          <Segmented
            block
            aria-label={t("cronJobs.dispatchMode")}
            options={[
              { label: t("cronJobs.editor.final"), value: "final" },
              { label: t("cronJobs.editor.stream"), value: "stream" },
            ]}
          />
        </Form.Item>
      </div>
      <div className={styles.options}>
        <Form.Item
          className={styles.inboxOption}
          name="save_result_to_inbox"
          data-settings-target="cronJobs.saveResultToInbox"
          label={t("cronJobs.saveResultToInbox")}
          valuePropName="checked"
        >
          <Switch aria-describedby={inboxHint} onChange={touchInbox} />
        </Form.Item>
        <p id={inboxHint} className={styles.hint}>
          {t("cronJobs.editor.fallback")}
        </p>
        {searchId === "cronJobs.dispatchMode" && (!agent || silent) && (
          <Alert
            type="info"
            data-settings-target="cronJobs.dispatchMode"
            message={t(
              silent
                ? "cronJobs.editor.silentNote"
                : "settingsCenter.searchAgentTaskOnly",
            )}
          />
        )}
        {!agent && searchId === "cronJobs.silentDelivery" && (
          <Alert
            type="info"
            data-settings-target="cronJobs.silentDelivery"
            message={t("settingsCenter.searchAgentTaskOnly")}
          />
        )}
        <div
          hidden={!agent}
          className={styles.silentRow}
          data-settings-target={agent ? "cronJobs.silentDelivery" : undefined}
        >
          <label htmlFor="dispatch_silent">
            {t("cronJobs.silentDelivery")}
          </label>
          <span className={styles.silentHelp}>
            <InlineHelp subject={t("cronJobs.silentDelivery")}>
              {t("cronJobs.silentDeliveryTooltip")}
            </InlineHelp>
          </span>
          <span className={styles.silentHint} id={silentHint}>
            {t("cronJobs.silentDeliveryTooltip")}
          </span>
          <Form.Item
            name={["dispatch", "silent"]}
            valuePropName="checked"
            noStyle
          >
            <Switch
              aria-label={t("cronJobs.silentDelivery")}
              aria-describedby={silentHint}
              disabled={!agent}
            />
          </Form.Item>
        </div>
      </div>
    </>
  );
}
