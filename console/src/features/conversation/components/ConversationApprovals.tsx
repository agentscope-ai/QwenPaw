import { supersedePendingCopy } from "../../../utils/pendingCopy";
import { useTranslation } from "react-i18next";
import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  useSyncExternalStore,
  useMemo,
} from "react";
import { parseErrorDetail } from "../../../utils/error";
import { bindApprovalRequest } from "../../../plugins/hostSdk/approvalRequest";
import { useChatListSnapshot } from "../../../plugins/registry/useChatExtensions";
import {
  chatExtensions,
  type ChatListSnapshot,
} from "../../../plugins/registry/chatExtensions";
import { ConversationPluginSurface } from "./plugins/ConversationChrome";
import type { PendingApproval } from "../../../api/modules/console";
import {
  approvalTarget,
  matchesApproval,
  ApprovalConflictError,
} from "../transport/approval";
import type { ConversationSession } from "../transport/execution";
import {
  ApprovalExpiredError,
  createApprovalDecision,
} from "../runtime/approval";
import { ConversationApprovalQueue } from "./ConversationApprovalQueue";
import styles from "./ConversationApprovals.module.less";

export interface ApprovalActivity {
  running: boolean;
  unknown: boolean;
}
type Decision = ReturnType<typeof createApprovalDecision>;

function approvalDeadline(a?: PendingApproval) {
  if (
    !a ||
    !Number.isFinite(a.created_at) ||
    !Number.isFinite(a.timeout_seconds) ||
    a.timeout_seconds <= 0
  )
    return 0;
  const end = (a.created_at + a.timeout_seconds) * 1000;
  return Number.isFinite(end) ? end : 0;
}

function approvalRenderer(
  lists: ChatListSnapshot,
  source: PendingApproval["source_type"],
) {
  return [...lists["approval.renderers"]]
    .reverse()
    .find((entry) => entry.item.sourceType === source);
}

function PluginApproval({
  approval,
  owner,
  entry,
}: {
  approval: PendingApproval;
  owner: Decision;
  entry: ChatListSnapshot["approval.renderers"][number];
}) {
  const { t } = useTranslation();
  const [onResolved, setOnResolved] = useState<() => void>();
  useLayoutEffect(() => {
    let active = true;
    let canConfirm = false;
    const current = () =>
      active &&
      approvalRenderer(
        chatExtensions.getListSnapshot(),
        entry.item.sourceType,
      ) === entry;
    const release = bindApprovalRequest(approval.request_id, {
      agentId: approval.owner_agent_id || approval.agent_id,
      sessionId: approval.session_id,
      async execute(send) {
        if (!current())
          throw new DOMException("Approval renderer retired", "AbortError");
        const response = await owner.executePlugin(send);
        canConfirm = response.ok;
        return response;
      },
    });
    setOnResolved(() => () => {
      if (canConfirm && current()) owner.confirmPluginResolved();
    });
    return () => {
      active = false;
      release();
    };
  }, [
    entry,
    approval.request_id,
    approval.session_id,
    approval.owner_agent_id,
    approval.agent_id,
    owner,
  ]);
  const data = useMemo(
    () => ({
      requestId: approval.request_id,
      sessionId: approval.session_id,
      rootSessionId: approval.root_session_id,
      agentId: approval.agent_id,
      toolName: approval.tool_name,
      severity: approval.severity,
      findingsCount: approval.findings_count,
      findingsSummary: approval.findings_summary,
      toolParams: structuredClone(approval.tool_params),
      createdAt: approval.created_at,
      timeoutSeconds: approval.timeout_seconds,
      sourceType: approval.source_type,
    }),
    [approval],
  );
  if (!onResolved) return null;
  const Renderer = entry.item.render;
  return (
    <ConversationPluginSurface
      entry={entry}
      field="approval.renderers"
      fallback={<p role="alert">{t("chat.approvals.pluginFailed")}</p>}
    >
      <Renderer approval={data} onResolved={onResolved} />
    </ConversationPluginSurface>
  );
}

function ApprovalDetails({
  approval: a,
  owner,
  onDismiss,
}: {
  approval: PendingApproval;
  owner: Decision;
  onDismiss(): void;
}) {
  const { t } = useTranslation();
  const extensions = useChatListSnapshot();
  const renderer = approvalRenderer(extensions, a.source_type);
  const requiresPlugin = useRef(a.source_type === "computer_use_app_access");
  if (renderer) requiresPlugin.current = true;
  const specialized = requiresPlugin.current;
  const state = useSyncExternalStore(owner.subscribe, owner.getSnapshot);
  const [now, setNow] = useState(Date.now());
  const [localError, setLocalError] = useState<{ message?: string }>();
  const [copyStatus, setCopyStatus] = useState<"copied" | "copyFailed">();
  const [pluginRevision, setPluginRevision] = useState(0);
  const copy = async (text: string) => {
    try {
      supersedePendingCopy();
      await navigator.clipboard.writeText(text);
      setCopyStatus("copied");
    } catch {
      setCopyStatus("copyFailed");
    }
  };
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const remaining = Math.max(0, Math.ceil((approvalDeadline(a) - now) / 1000));
  const terminal = ["approved", "denied", "resolved", "unavailable"].includes(
    state.status,
  );
  const busy = state.checking || state.status === "submitting";
  const canDecide =
    remaining > 0 &&
    !state.conflict &&
    !busy &&
    ["pending", "rejected"].includes(state.status);
  const verify = useRef<HTMLButtonElement>(null);
  useLayoutEffect(() => {
    const button = verify.current;
    if (!button || button !== document.activeElement) return;
    // A new alert may push the focused action below the scrollable card.
    const panel = button.closest<HTMLElement>("[data-approval-id]");
    if (!panel) return;
    const delta =
      button.getBoundingClientRect().bottom -
      panel.getBoundingClientRect().bottom;
    if (delta > 0) panel.scrollTop += delta + 8;
  }, [localError, state.conflict, terminal]);
  const run = async (action: () => Promise<unknown>) => {
    setLocalError(undefined);
    try {
      await action();
    } catch (error) {
      if (error instanceof ApprovalExpiredError) {
        setNow(Date.now());
        return;
      }
      if (error instanceof ApprovalConflictError) return;
      const detail = parseErrorDetail(error);
      setLocalError({
        message:
          typeof detail === "string"
            ? detail
            : error instanceof Error
            ? error.message
            : undefined,
      });
    }
  };
  const rule = a.approval_behavior === "session_rule";
  const app = a.approval_behavior === "session_app";
  const hint = rule
    ? t("chat.approvals.hintRule")
    : app
    ? t("chat.approvals.hintApp")
    : a.approval_behavior === "once"
    ? t("chat.approvals.hintOnce")
    : a.approval_behavior === "strict"
    ? t("chat.approvals.hintStrict")
    : t("chat.approvals.hintDefault");
  return (
    <article aria-label={t("chat.approvals.article", { tool: a.tool_name })}>
      <div className={styles.progress}>
        <span role="status">
          {state.checking
            ? t("chat.approvals.checking")
            : t(`chat.approvals.status.${state.status}`)}
        </span>
        {!terminal && (
          <span>{t("chat.approvals.remaining", { seconds: remaining })}</span>
        )}
      </div>
      {!specialized && <p>{hint}</p>}
      <div className={styles.metadata}>
        <p>
          {t("chat.approvals.owners", {
            owner: a.owner_agent_id || a.agent_id,
            agent: a.agent_id,
          })}
        </p>
        <p>
          {t("chat.approvals.source", {
            source: a.tool_source || a.source_type,
            severity: a.severity,
            count: a.findings_count,
          })}
        </p>
      </div>
      <div className={styles.findings}>
        <strong>{a.findings_summary}</strong>
        <button type="button" onClick={() => void copy(a.findings_summary)}>
          {t("chat.approvals.copyFindings")}
        </button>
      </div>
      {a.reasoning && <p>{a.reasoning}</p>}
      {a.exact_target && (
        <p>
          {t("chat.approvals.exact")}
          <code>{a.exact_target}</code>
        </p>
      )}
      {a.similar_target && (
        <p>
          {t("chat.approvals.similar")}
          <code>{a.similar_target}</code>
        </p>
      )}
      <details className={styles.params}>
        <summary>
          {app ? t("chat.approvals.appDetails") : t("chat.approvals.params")}
        </summary>
        <pre>{JSON.stringify(a.tool_params, null, 2)}</pre>
        <button
          type="button"
          onClick={() => void copy(JSON.stringify(a.tool_params, null, 2))}
        >
          {t("chat.approvals.copyParams")}
        </button>
      </details>
      {copyStatus && <p role="status">{t(`chat.approvals.${copyStatus}`)}</p>}
      {remaining === 0 && !terminal && <p>{t("chat.approvals.expired")}</p>}
      {state.conflict && !terminal && (
        <p role="alert">
          {t(
            state.conflict === "missing"
              ? "chat.approvals.missing"
              : "chat.approvals.conflict",
          )}
        </p>
      )}
      {localError && !terminal && (
        <p role="alert">
          {localError.message || t("chat.approvals.operationFailed")}
        </p>
      )}
      {specialized &&
        !terminal &&
        (renderer ? (
          <fieldset disabled={!canDecide}>
            <legend className={styles.pluginLabel}>
              {t("chat.approvals.pluginApproval")}
            </legend>
            <PluginApproval
              key={renderer.registrationId + ":" + pluginRevision}
              approval={a}
              owner={owner}
              entry={renderer}
            />
          </fieldset>
        ) : (
          <p role="alert">{t("chat.approvals.pluginMissing")}</p>
        ))}
      <div className={styles.actions}>
        {!terminal && !specialized && (
          <>
            <button
              type="button"
              disabled={!canDecide}
              onClick={() => {
                void run(() =>
                  owner.decide("approve", rule ? "exact" : undefined),
                );
              }}
            >
              {rule
                ? t("chat.approvals.allowExact")
                : app
                ? t("chat.approvals.allowApp")
                : t("chat.approvals.approveOnce")}
            </button>
            {rule && a.is_generalized && a.similar_target && (
              <button
                type="button"
                disabled={!canDecide}
                onClick={() => {
                  void run(() => owner.decide("approve", "similar"));
                }}
              >
                {t("chat.approvals.allowSimilar")}
              </button>
            )}
            <button
              type="button"
              disabled={!canDecide}
              onClick={() => {
                void run(() => owner.decide("deny"));
              }}
            >
              {app ? t("chat.approvals.denyApp") : t("chat.approvals.denyOnce")}
            </button>
          </>
        )}
        <button
          type="button"
          ref={verify}
          aria-disabled={busy}
          aria-busy={state.checking}
          onKeyDown={(event) => {
            if (event.repeat && event.key === "Enter") event.preventDefault();
          }}
          onClick={() => {
            if (busy) return;
            if (terminal) return onDismiss();
            void run(async () => {
              if (await owner.check())
                setPluginRevision((revision) => revision + 1);
            });
          }}
        >
          {t(terminal ? "chat.approvals.dismiss" : "chat.approvals.check")}
        </button>
      </div>
    </article>
  );
}

export function ConversationApprovals({
  session,
  approvals,
  onActivity,
  focusedRequestId,
  focusKey,
}: {
  session: ConversationSession;
  approvals: readonly PendingApproval[];
  onActivity(activity: ApprovalActivity): void;
  focusedRequestId?: string | null;
  focusKey?: string;
}) {
  const { t } = useTranslation();
  const entries = useRef(
    new Map<
      string,
      {
        approval: PendingApproval;
        listed: boolean;
        owner: Decision;
        unsubscribe(): void;
      }
    >(),
  );
  const dismissed = useRef(new Set<string>());
  const [, setRevision] = useState(0);
  const report = useRef(onActivity);
  report.current = onActivity;
  const publish = () => {
    const states = [...entries.current.values()].map((entry) =>
      entry.owner.getSnapshot(),
    );
    report.current({
      running: states.some(
        (state) => state.checking || state.status === "submitting",
      ),
      unknown: states.some((state) => state.status === "unknown"),
    });
  };
  useLayoutEffect(() => {
    const current = entries.current;
    return () => {
      current.forEach(({ owner, unsubscribe }) => {
        unsubscribe();
        owner.dispose();
      });
      current.clear();
      report.current({ running: false, unknown: false });
    };
  }, []);
  useLayoutEffect(() => {
    let changed = false;
    const byId = new Map<string, PendingApproval | null>();
    for (const row of approvals) {
      if (row.request_id?.trim())
        byId.set(row.request_id, byId.has(row.request_id) ? null : row);
    }
    // Only the transition invalidates an in-progress check. Repeated empty
    // polls must allow the authoritative status request to settle.
    for (const [id, entry] of entries.current) {
      const listed = byId.has(id);
      if (!listed && entry.listed) entry.owner.reportConflict("missing");
      entry.listed = listed;
    }
    for (const [requestId, approval] of byId) {
      const previous = entries.current.get(requestId);
      if (
        !approval ||
        (previous &&
          !matchesApproval(approvalTarget(previous.approval), approval))
      ) {
        previous?.owner.reportConflict();
        continue;
      }
      if (
        (approval.owner_agent_id || approval.agent_id) !== session.agentId ||
        approval.root_session_id !== session.runtimeSessionId ||
        dismissed.current.has(approval.request_id)
      )
        continue;

      if (previous) {
        if (previous.approval !== approval) {
          previous.approval = approval;
          changed = true;
        }
        continue;
      }

      const owner = createApprovalDecision(session, approvalTarget(approval), {
        deadline: () =>
          approvalDeadline(entries.current.get(requestId)?.approval),
      });
      entries.current.set(approval.request_id, {
        approval,
        listed: true,
        owner,
        unsubscribe: owner.subscribe(publish),
      });
      changed = true;
    }
    // Keep locally observed requests until acknowledged: a poll removing a request
    // must not discard an in-flight decision or its unknown outcome.
    if (changed) setRevision((value) => value + 1);
  }, [approvals, session]);
  const items = [...entries.current.values()].map((entry) => ({
    ...entry,
    requestId: entry.approval.request_id,
    title: t("chat.approvals.heading", {
      tool: entry.approval.tool_display_name || entry.approval.tool_name,
    }),
  }));
  if (!items.length) return null;
  return (
    <ConversationApprovalQueue
      focusedRequestId={focusedRequestId}
      focusKey={focusKey}
      items={items}
      renderItem={({ approval, owner, requestId, unsubscribe }) => (
        <ApprovalDetails
          approval={approval}
          owner={owner}
          onDismiss={() => {
            dismissed.current.add(requestId);
            unsubscribe();
            owner.dispose();
            entries.current.delete(requestId);
            publish();
            setRevision((value) => value + 1);
          }}
        />
      )}
    />
  );
}
