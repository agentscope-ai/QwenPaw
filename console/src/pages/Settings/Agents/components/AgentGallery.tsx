import { CopyableValue } from "@/components/interaction/CopyableValue";
import { DetailDescription } from "@/components/interaction/DetailDescription";
import detail from "@/components/interaction/RecordDetail.module.less";
import ReactMarkdown from "react-markdown";
import { parseErrorDetail } from "@/utils/error";
import { useSize } from "ahooks";
import { useRef, useState } from "react";
import { Dropdown, Empty, Spin } from "antd";
import {
  GripVertical,
  Ellipsis,
  LockKeyhole,
  ChevronRight,
} from "lucide-react";
import {
  DndContext,
  PointerSensor,
  KeyboardSensor,
  closestCenter,
  useSensor,
  useSensors,
} from "@dnd-kit/core";
import {
  SortableContext,
  verticalListSortingStrategy,
  sortableKeyboardCoordinates,
  useSortable,
} from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";

import { useTranslation } from "react-i18next";
import { ResponsiveDetail } from "@/components/interaction/ResponsiveDetail";
import { ActionConfirmation } from "@/components/interaction/ActionConfirmation";
import { CollectionToolbar } from "@/pages/Agent/CollectionToolbar";
import { useAppMessage } from "@/hooks/useAppMessage";
import { AgentStatusIndicator } from "@/components/AgentStatusIndicator";
import { resolveAgentStatus } from "@/components/AgentStatusIndicator/status";
import { getAgentDisplayName } from "@/utils/agentDisplayName";
import type { AgentSummary } from "@/api/types/agents";
import styles from "./AgentGallery.module.less";

interface AgentGalleryProps {
  currentId?: string;
  agents: AgentSummary[];
  loading: boolean;
  reordering: boolean;
  onEdit: (agent: AgentSummary) => void;
  onCopy: (agent: AgentSummary) => void;
  onDelete: (agentId: string) => Promise<void>;
  onToggle: (agentId: string, currentEnabled: boolean) => Promise<void>;
  onPin: (agentId: string, currentPinned: boolean) => void;
  onReorder: (activeId: string, overId: string) => void;
}

const autoScrollOptions = { interval: 16 };
const pointerSensorOptions = { activationConstraint: { distance: 6 } };
const keyboardSensorOptions = { coordinateGetter: sortableKeyboardCoordinates };

type Decision = {
  agent: AgentSummary;
  action: "delete" | "enable" | "disable";
  opener: HTMLElement;
};
function isStarting(agent: AgentSummary) {
  return (
    agent.enabled &&
    (agent.startup_status === "starting" || agent.startup_status === "pending")
  );
}
function AgentRow({
  agent,
  name,
  duplicate,
  group,
  filtered,
  compact,
  actions,
  ask,
}: {
  agent: AgentSummary;
  name: string;
  duplicate: boolean;
  group: AgentSummary[];
  filtered: boolean;
  compact: boolean;
  actions: AgentGalleryProps;
  ask: (decision: Decision) => void;
}) {
  const { t } = useTranslation();
  const more = useRef<HTMLButtonElement>(null);
  const fixed = agent.id === "default",
    starting = isStarting(agent);
  const disabled = actions.loading || actions.reordering;
  const movable = !fixed && !disabled && !filtered && group.length > 1;
  const drag = useSortable({ id: agent.id, disabled: !movable });
  const label = duplicate ? name + " · " + agent.id : name;
  const model =
    agent.backend === "qwenpaw"
      ? agent.active_model?.model || t("agent.modelPlaceholder")
      : agent.backend_model || agent.backend;
  const status = resolveAgentStatus(agent.startup_status, agent.enabled);
  const index = group.indexOf(agent);
  const pin = t(agent.pinned ? "agent.unpinAgent" : "agent.pinAgent");
  const edit = t(status === "failed" ? "agent.directory.check" : "common.edit");
  const power = t(agent.enabled ? "common.disable" : "common.enable");
  const command = (key: string) => {
    const button = more.current;
    if (!button) return;
    button.focus({ preventScroll: true });
    if (disabled || fixed) return;
    if (key === "copy") return actions.onCopy(agent);
    if (key === "pin") return actions.onPin(agent.id, !!agent.pinned);
    if (key === "delete") {
      if (!starting) ask({ agent, action: "delete", opener: button });
      return;
    }
    if (key !== "up" && key !== "down") return;
    const target = group[index + (key === "up" ? -1 : 1)];
    if (movable && target) {
      actions.onReorder(agent.id, target.id);
      requestAnimationFrame(
        () => button.scrollIntoView?.({ block: "nearest" }),
      );
    }
  };
  return (
    <article
      role="row"
      ref={drag.setNodeRef}
      data-agent-status={status}
      data-dragging={drag.isDragging || undefined}
      className={styles.row}
      style={{
        transform: CSS.Transform.toString(drag.transform),
        transition: drag.transition,
      }}
      onClick={(event) => {
        const target = event.target;
        if (
          !(target instanceof Element) ||
          !event.currentTarget.contains(target) ||
          target.closest("button,a,[data-actions]") ||
          window.getSelection()?.toString()
        )
          return;
        const button = event.currentTarget.querySelector<HTMLButtonElement>(
          "button[aria-expanded]",
        );
        button?.focus();
        button?.click();
      }}
    >
      <div role="cell" className={styles.identity}>
        {fixed ? (
          <span
            className={styles.lock}
            role="img"
            aria-label={t("agent.defaultPinned")}
            title={t("agent.defaultPinned")}
          >
            <LockKeyhole size={14} />
          </span>
        ) : (
          <button
            ref={drag.setActivatorNodeRef}
            type="button"
            className={styles.grip}
            {...drag.attributes}
            {...drag.listeners}
            disabled={!movable}
            title={t("agent.dragHandleTooltip")}
            aria-label={t("agent.dragHandleTooltip") + " " + label}
          >
            <GripVertical size={16} />
          </button>
        )}
        <div className={styles.line}>
          <ResponsiveDetail
            compact={compact}
            placement="bottomLeft"
            title={name}
            triggerTitle={t("agent.directory.details") + " · " + label}
            triggerClassName={styles.name}
            bodyClassName={detail.body}
            trigger={
              <>
                {name}
                {duplicate && (
                  <span className={styles.srOnly}> · {agent.id}</span>
                )}
                <ChevronRight size={14} aria-hidden />
              </>
            }
          >
            {agent.description?.trim() && (
              <DetailDescription>
                <ReactMarkdown>{agent.description}</ReactMarkdown>
              </DetailDescription>
            )}
            <dl>
              <div>
                <dt>{t("agent.directory.status")}</dt>
                <dd>{t("agent.status." + status)}</dd>
              </div>
              <div>
                <dt>{t("agent.modelColumn")}</dt>
                <dd>{model}</dd>
              </div>
              <div>
                <dt>{t("agent.directory.backend")}</dt>
                <dd>
                  {agent.backend === "qwenpaw" ? "QwenPaw" : agent.backend}
                </dd>
              </div>
            </dl>
            <dl>
              <div>
                <dt>{t("agent.id")}</dt>
                <dd>
                  <CopyableValue label={t("agent.id")} value={agent.id} />
                </dd>
              </div>
              {agent.workspace_dir && (
                <div>
                  <dt>{t("agent.workspace")}</dt>
                  <dd>
                    <CopyableValue
                      label={t("agent.workspace")}
                      value={agent.workspace_dir}
                    />
                  </dd>
                </div>
              )}
            </dl>
          </ResponsiveDetail>
          {actions.currentId === agent.id && (
            <small>{t("agent.directory.current")}</small>
          )}
          {!fixed && agent.pinned && <small>{t("agent.pinned")}</small>}
          {duplicate && <code>{agent.id}</code>}
        </div>
      </div>
      <div role="cell" className={styles.model}>
        {model}
      </div>
      <div role="cell" className={styles.backend}>
        {agent.backend === "qwenpaw" ? "QwenPaw" : agent.backend}
      </div>
      <div role="cell" className={styles.status}>
        <span aria-hidden="true">
          <AgentStatusIndicator
            status={agent.startup_status}
            enabled={agent.enabled}
          />
        </span>
        {t("agent.status." + status)}
      </div>
      <div role="cell" data-actions className={styles.actions}>
        {fixed ? (
          <button
            type="button"
            disabled={disabled}
            aria-label={t("common.copy") + " " + label}
            onClick={() => actions.onCopy(agent)}
          >
            {t("common.copy")}
          </button>
        ) : (
          <>
            <button
              type="button"
              className={styles.edit}
              disabled={disabled}
              aria-label={edit + " " + label}
              onClick={() => actions.onEdit(agent)}
            >
              {edit}
            </button>
            <button
              type="button"
              disabled={disabled || starting}
              title={starting ? t("agent.status.waitUntilStarted") : undefined}
              aria-label={power + " " + label}
              onClick={(e) =>
                ask({
                  agent,
                  action: agent.enabled ? "disable" : "enable",
                  opener: e.currentTarget,
                })
              }
            >
              {power}
            </button>
            <Dropdown
              trigger={["click"]}
              autoFocus
              disabled={disabled}
              menu={{
                onClick: ({ key }) => command(key),
                items: [
                  { key: "copy", label: t("common.copy") },
                  { key: "pin", label: pin },
                  ...(movable
                    ? [
                        {
                          key: "up",
                          label: t("agent.directory.up"),
                          disabled: index <= 0,
                        },
                        {
                          key: "down",
                          label: t("agent.directory.down"),
                          disabled: index >= group.length - 1,
                        },
                      ]
                    : [
                        {
                          key: "hint",
                          disabled: true,
                          label: t(
                            filtered
                              ? "agent.directory.clear"
                              : "agent.directory.alone",
                          ),
                        },
                      ]),
                  { type: "divider" },
                  {
                    key: "delete",
                    danger: true,
                    disabled: starting,
                    label: t(
                      starting ? "agent.directory.wait" : "common.delete",
                    ),
                  },
                ],
              }}
            >
              <button
                ref={more}
                type="button"
                disabled={disabled}
                aria-label={t("agent.directory.more") + " " + label}
              >
                <Ellipsis size={18} />
              </button>
            </Dropdown>
          </>
        )}
      </div>
    </article>
  );
}

export function AgentGallery(props: AgentGalleryProps) {
  const { agents, loading } = props;
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const input = useRef<HTMLInputElement>(null);
  const root = useRef<HTMLDivElement>(null);
  const size = useSize(root);
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState("all");
  const [decision, setDecision] = useState<Decision | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const dismissed = useRef(false);
  const sensors = useSensors(
    useSensor(PointerSensor, pointerSensorOptions),
    useSensor(KeyboardSensor, keyboardSensorOptions),
  );
  const enabled = agents.filter((a) => a.enabled).length;
  const pinned = agents.filter((a) => a.id !== "default" && a.pinned);
  const regular = agents.filter((a) => a.id !== "default" && !a.pinned);
  const term = query.trim().toLowerCase();
  const names = agents.map((a) => getAgentDisplayName(a, t));
  const seen = new Set<string>();
  const repeated = new Set<string>();
  for (const name of names) {
    if (seen.has(name)) repeated.add(name);
    seen.add(name);
  }
  const visible = agents.filter(
    (a, i) =>
      (status === "all" || a.enabled === (status === "enabled")) &&
      [a.id, names[i], a.backend, a.active_model?.model, a.backend_model].some(
        (value) => value?.toLowerCase().includes(term),
      ),
  );
  const close = () => {
    const opener = decision?.opener;
    dismissed.current = true;
    setDecision(null);
    setError("");
    requestAnimationFrame(() => {
      (opener?.isConnected && !opener.matches(":disabled")
        ? opener
        : input.current
      )?.focus();
    });
  };
  const ask = (next: Decision) => {
    dismissed.current = false;
    setDecision(next);
  };
  const confirm = async () => {
    if (!decision || saving) return;
    const { agent, action } = decision;
    setSaving(true);
    try {
      if (action === "delete") await props.onDelete(agent.id);
      else await props.onToggle(agent.id, agent.enabled);
      if (!dismissed.current) close();
    } catch (reason) {
      const parsed = parseErrorDetail(reason);
      const description = typeof parsed === "string" ? parsed : parsed?.message;
      const detail =
        typeof description === "string" &&
        description.trim() &&
        !/^[\s]*[<{[]/.test(description)
          ? description.trim()
          : t(
              action === "delete" ? "agent.deleteFailed" : "agent.toggleFailed",
            );
      if (dismissed.current) message.error(detail);
      else setError(detail);
    } finally {
      setSaving(false);
    }
  };
  const selected = agents.find((a) => a.id === decision?.agent.id);
  const changed =
    !selected ||
    isStarting(selected) ||
    selected.enabled !== decision?.agent.enabled;
  return (
    <div ref={root} className={styles.directory}>
      <CollectionToolbar
        counts={[agents.length, enabled, agents.length - enabled]}
        status={status}
        onStatus={setStatus}
        query={query}
        onQuery={setQuery}
        searchRef={input}
        placeholder={t("agent.directory.search")}
        matched={visible.length}
        onReset={() => {
          setQuery("");
          setStatus("all");
        }}
      />
      <Spin spinning={loading}>
        <DndContext
          sensors={sensors}
          autoScroll={autoScrollOptions}
          collisionDetection={closestCenter}
          onDragEnd={({ active, over }) => {
            if (!over || active.id === over.id) return;
            const from = agents.find((a) => a.id === active.id),
              to = agents.find((a) => a.id === over.id);
            if (
              !from ||
              !to ||
              !!from.pinned !== !!to.pinned ||
              to.id === "default"
            ) {
              message.info(t("agent.directory.group"));
              return;
            }
            props.onReorder(from.id, to.id);
          }}
        >
          <SortableContext
            items={visible.map((a) => a.id)}
            strategy={verticalListSortingStrategy}
          >
            <div
              role="table"
              aria-label={t("agent.directory.list")}
              className={styles.table}
            >
              <div className={styles.head} role="row">
                {["identity", "model", "backend", "status", "actions"].map(
                  (key) => (
                    <span key={key} role="columnheader">
                      {t("agent.directory." + key)}
                    </span>
                  ),
                )}
              </div>
              {visible.map((agent) => {
                const name = getAgentDisplayName(agent, t);
                return (
                  <AgentRow
                    key={agent.id}
                    agent={agent}
                    name={name}
                    duplicate={repeated.has(name)}
                    group={agent.pinned ? pinned : regular}
                    filtered={!!term || status !== "all"}
                    compact={(size?.width ?? window.innerWidth) < 768}
                    actions={{
                      ...props,
                      reordering: props.reordering || saving,
                    }}
                    ask={ask}
                  />
                );
              })}
            </div>
          </SortableContext>
        </DndContext>
        {!loading && !visible.length && (
          <Empty description={t("agent.directory.empty")} />
        )}
      </Spin>
      {decision && (
        <ActionConfirmation
          title={t("agent.directory.confirm", {
            action: t("common." + decision.action),
            name: getAgentDisplayName(decision.agent, t),
          })}
          confirmLabel={
            changed && !saving
              ? t("common.close")
              : error
              ? t("agent.directory.retry")
              : t("common." + decision.action)
          }
          danger={decision.action === "delete"}
          busy={saving}
          onClose={close}
          onConfirm={changed ? close : confirm}
        >
          <div className={styles.confirmation}>
            <code>ID · {decision.agent.id}</code>
            <p>{t("agent." + decision.action + "ConfirmDesc")}</p>
            {decision.agent.id === props.currentId && (
              <div className={styles.risk}>{t("agent.directory.fallback")}</div>
            )}
            {!saving && (changed || error) && (
              <p role="alert">
                {changed ? t("agent.directory.changed") : error}
              </p>
            )}
          </div>
        </ActionConfirmation>
      )}
    </div>
  );
}
