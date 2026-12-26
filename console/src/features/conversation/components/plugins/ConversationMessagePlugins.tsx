import { useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import {
  useChatListSnapshot,
  useChatScalarSnapshot,
} from "../../../../plugins/registry/useChatExtensions";
import type {
  ChatActionSpec,
  ChatActionTarget,
  ChatCardItem,
  WelcomeRenderProps,
  ChatResponseRenderFn,
  ChatResponseSlotFn,
} from "../../../../plugins/registry/types";
import { chatExtensions } from "../../../../plugins/registry/chatExtensions";
import { actionOverride, isActionCurrent } from "./actionOverride";
import { auditStore } from "../../../../plugins/registry/audit";
import type { ConversationRow } from "../../domain/conversationRows";
import styles from "./ConversationMessagePlugins.module.less";
import { orderedSlots } from "./orderedPluginItems";
import { usePluginCallback } from "./usePluginCallback";
import { ConversationPluginSurface } from "./ConversationChrome";

/** Detached display input, not an SDK response builder or a persistent entity. */
function displayData(row: ConversationRow): Record<string, unknown> {
  const messages = structuredClone(row.records.map((record) => record.message));
  for (const message of messages) {
    if (typeof message.content === "string")
      message.content = [{ type: "text", text: message.content }];
  }
  return {
    [row.kind === "request" ? "input" : "output"]: messages,
    metadata: row.turnId ? { turn_id: row.turnId } : {},
    conversation: {
      ...row.records[0]?.scope,
      turnId: row.turnId,
      partial: row.partial,
      viewKey: row.key,
    },
  };
}
function Invoke({
  render,
  row,
  isLast,
  fallback,
}: {
  render: ChatResponseRenderFn | ChatResponseSlotFn;
  row: ConversationRow;
  isLast: boolean;
  fallback: () => ReactNode;
}) {
  return <>{render({ data: displayData(row), isLast, fallback })}</>;
}

function MessageCard({
  card,
  row,
  isLast,
  onSubmit,
}: {
  card: ChatCardItem;
  row: ConversationRow;
  isLast: boolean;
  onSubmit?: WelcomeRenderProps["onSubmit"];
}) {
  const guardedSubmit = usePluginCallback(card, onSubmit);
  const Renderer = card.render;
  return (
    <Renderer
      code={card.cardName}
      data={displayData(row)}
      id={row.key}
      index={0}
      isLast={isLast}
      context={{
        onInput: { disabled: !onSubmit, onSubmit: onSubmit && guardedSubmit },
      }}
    />
  );
}

export function ConversationMessagePlugins({
  row,
  isLast,
  children,
  actions,
  onSubmit,
}: {
  onSubmit?: WelcomeRenderProps["onSubmit"];
  row: ConversationRow;
  isLast: boolean;
  children: ReactNode;
  actions: ReactNode;
}) {
  const lists = useChatListSnapshot();
  const scalars = useChatScalarSnapshot();
  const renderField =
    row.kind === "request" ? "request.render" : "response.render";
  const replacement = scalars[renderField];
  const slots = (side: "prepend" | "append") => {
    const field = `${row.kind}.${side}` as const;
    const entries = orderedSlots(field, lists[field]);
    if (!entries.length) return null;
    return (
      <div className={styles.slots} data-kind={row.kind} data-side={side}>
        {entries.map(({ entry, value: render }) => (
          <div key={entry.registrationId} className={styles.item}>
            <ConversationPluginSurface entry={entry} field={field}>
              <Invoke
                render={render}
                row={row}
                isLast={isLast}
                fallback={() => null}
              />
            </ConversationPluginSurface>
          </div>
        ))}
      </div>
    );
  };
  const before = slots("prepend");
  const after = slots("append");
  const fallback =
    row.kind === "response" ? (
      <>
        {before}
        {children}
        {after}
        {actions}
      </>
    ) : (
      <>
        {children}
        {actions}
      </>
    );
  const main = replacement?.value ? (
    <ConversationPluginSurface
      entry={replacement}
      field={renderField}
      fallback={fallback}
    >
      <Invoke
        render={replacement.value}
        row={row}
        isLast={isLast}
        fallback={() => fallback}
      />
    </ConversationPluginSurface>
  ) : (
    fallback
  );
  const defaultCard =
    row.kind === "request" ? (
      <>
        {before}
        {main}
        {after}
      </>
    ) : (
      main
    );
  const cardName =
    row.kind === "request"
      ? "AgentScopeRuntimeRequestCard"
      : "AgentScopeRuntimeResponseCard";
  const registration = [...lists.cards]
    .reverse()
    .find((entry) => entry.item.cardName === cardName);
  return registration ? (
    <ConversationPluginSurface
      entry={registration}
      field={`cards:${cardName}`}
      fallback={defaultCard}
    >
      <MessageCard
        card={registration.item}
        row={row}
        isLast={isLast}
        onSubmit={onSubmit}
      />
    </ConversationPluginSurface>
  ) : (
    defaultCard
  );
}

function Action({
  isCurrent,
  spec,
  row,
  pluginId,
  field,
}: {
  isCurrent: () => boolean;
  spec: ChatActionSpec;
  row: ConversationRow;
  pluginId: string;
  field: string;
}) {
  const { t } = useTranslation();
  const busy = useRef(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState(false);
  if (spec.render) return spec.render({ data: displayData(row) });
  if (!spec.onClick) return null;
  return (
    <>
      <button
        type="button"
        aria-label={spec.id}
        aria-disabled={pending || undefined}
        aria-busy={pending}
        onClick={async () => {
          if (busy.current || !isCurrent()) return;
          busy.current = true;
          setPending(true);
          setError(false);
          try {
            await spec.onClick!({ data: displayData(row) });
          } catch {
            setError(true);
            auditStore.record({
              kind: "chat.error",
              field,
              pluginId,
              detail: "Chat action failed",
              timestamp: Date.now(),
            });
          } finally {
            busy.current = false;
            setPending(false);
          }
        }}
      >
        {spec.icon ?? spec.id}
      </button>
      {error && <span role="alert">{t("chat.pluginActionFailed")}</span>}
    </>
  );
}

export function ConversationActionSlot({
  row,
  target,
  children,
  isSourceCurrent,
}: {
  row: ConversationRow;
  target: ChatActionTarget;
  children: ReactNode;
  isSourceCurrent?: () => boolean;
}) {
  const lists = useChatListSnapshot();
  const entry = actionOverride(lists, row.kind, target);
  if (!entry) return children;
  if (entry.item.replacement === null) return null;
  return (
    <ConversationPluginSurface
      entry={entry}
      field="action.overrides"
      fallback={children}
    >
      <Action
        key={entry.registrationId}
        isCurrent={() =>
          (isSourceCurrent?.() ?? true) &&
          actionOverride(chatExtensions.getListSnapshot(), row.kind, target) ===
            entry
        }
        spec={entry.item.replacement}
        row={row}
        pluginId={entry.pluginId}
        field="action.overrides"
      />
    </ConversationPluginSurface>
  );
}

export function ConversationPluginActions({ row }: { row: ConversationRow }) {
  const lists = useChatListSnapshot();
  const field = row.kind === "request" ? "requestActions" : "actions";
  return (
    <>
      {lists[field].map((entry) => {
        const target = { pluginId: entry.pluginId, id: entry.item.id };
        const isSourceCurrent = () =>
          chatExtensions.getListSnapshot()[field].includes(entry);
        return (
          <ConversationActionSlot
            key={entry.registrationId}
            row={row}
            target={target}
            isSourceCurrent={isSourceCurrent}
          >
            <ConversationPluginSurface entry={entry} field={field}>
              <Action
                isCurrent={() =>
                  isSourceCurrent() && isActionCurrent(lists, row.kind, target)
                }
                spec={entry.item.item}
                row={row}
                pluginId={entry.pluginId}
                field={field}
              />
            </ConversationPluginSurface>
          </ConversationActionSlot>
        );
      })}
    </>
  );
}
