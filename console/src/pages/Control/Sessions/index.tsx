import { useContext, useRef, useMemo, useState, useEffect } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { Pagination } from "antd";
import {
  Archive,
  ChevronDown,
  ListChecks,
  LoaderCircle,
  MessageSquare,
  Search,
  TriangleAlert,
  X,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import api from "@/api";
import { CollectionPageShell } from "@/components/PageShell";
import { useAgentStore } from "@/stores/agentStore";
import { OsWindowSizeContext } from "@/os/osWindowSizeContext";
import { getChannelLabel } from "@/utils/channel";
import { useSessions } from "./useSessions";
import { FilterBar, SessionRow, SortMenu, type Session } from "./components";
import { SelectionBar } from "./components/SelectionBar";
import { SessionConfirmation } from "./components/SessionConfirmation";
import { timeLabels, type RowAction } from "./components/SessionRow";
import {
  sessionResults,
  sessionHints,
  type Decision,
  type Ordering,
  type Scope,
} from "./components/constants";
import styles from "./index.module.less";

const PAGE_SIZE = 10;
const MOBILE_PAGE_SIZE = 20;
const EMPTY = { user: "", channel: "" };
const COMPACT_LAYOUT_QUERY = "(max-width: 1024px)";

function useCompactLayout() {
  const windowWidth = useContext(OsWindowSizeContext);
  const [compact, setCompact] = useState(
    () => window.matchMedia(COMPACT_LAYOUT_QUERY).matches,
  );
  useEffect(() => {
    const mq = window.matchMedia(COMPACT_LAYOUT_QUERY);
    const update = () => setCompact(mq.matches);
    mq.addEventListener("change", update);
    return () => mq.removeEventListener("change", update);
  }, []);
  return windowWidth === null ? compact : windowWidth <= 1024;
}

export default function SessionsPage() {
  const location = useLocation();
  return <SessionsManager key={location.key} />;
}

function SessionsManager() {
  const catalog = useSessions();
  const [title, setTitle] = useState("");
  const [scope, setScope] = useState<Scope>(EMPTY);
  // Navigation starts a fresh search. Tab changes retain filters but never
  // carry selections, drafts or pending confirmations to another collection.
  return (
    <Collection
      key={JSON.stringify([catalog.agentId, catalog.activeTab])}
      catalog={catalog}
      title={title}
      scope={scope}
      filter={(next: string, filters: Scope) => {
        setTitle(next);
        setScope(filters);
      }}
    />
  );
}

function Collection({
  catalog,
  title,
  scope,
  filter,
}: {
  catalog: ReturnType<typeof useSessions>;
  title: string;
  scope: Scope;
  filter: (next: string, scope: Scope) => void;
}) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const compact = useCompactLayout();
  const {
    agentId,
    sessions,
    activeTab,
    activeCount,
    archivedCount,
    loading,
    error,
  } = catalog;
  const owner =
    useAgentStore(
      (state) => state.agents.find((agent) => agent.id === agentId)?.name,
    ) || agentId;
  const archived = activeTab === "archived";
  const mainTime = archived ? "archived_at" : "updated_at";
  const [order, setOrder] = useState<Ordering>({
    field: mainTime,
    descending: true,
  });
  const [page, setPage] = useState(1);
  const [limit, setLimit] = useState(MOBILE_PAGE_SIZE);
  const [channels, setChannels] = useState<string[]>([]);
  const [choosing, setChoosing] = useState(false);
  const [selected, setSelected] = useState(new Set<string>());
  const [decision, setDecision] = useState<Decision | null>(null);
  const [failure, setFailure] = useState<Decision | null>(null);
  const [confirmFailed, setConfirmFailed] = useState(false);
  const [pending, setPending] = useState(false);
  const busy = useRef(false);
  const [editing, setEditing] = useState<string | null>(null);
  const content = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLElement | null>(null);
  const batch = selected.size > 0 || (compact && choosing);
  useEffect(() => {
    if (!compact) setChoosing(false);
  }, [compact]);
  const blocked = loading || !!error || pending;
  const results = useMemo(
    () => sessionResults(sessions, title, scope, order),
    [sessions, title, scope, order],
  );
  const hints = useMemo(() => sessionHints(sessions), [sessions]);
  const current = Math.min(
    page,
    Math.max(1, Math.ceil(results.length / PAGE_SIZE)),
  );
  const shown = compact
    ? results.slice(0, limit)
    : results.slice((current - 1) * PAGE_SIZE, current * PAGE_SIZE);
  // An editor never follows its position to another page or filtered row.
  if (editing !== null && !shown.some((row) => row.id === editing))
    setEditing(null);
  const picked = shown.filter((row) => selected.has(row.id)).length;
  const outside =
    selected.size - results.filter((row) => selected.has(row.id)).length;
  const options = useMemo(
    () =>
      Array.from(
        new Set([
          ...channels,
          ...sessions.map((row) => row.channel).filter(Boolean),
        ]),
      ),
    [channels, sessions],
  );

  useEffect(() => {
    const controller = new AbortController();
    api
      .listChannelTypes({ agentId, signal: controller.signal })
      .then(setChannels)
      .catch((reason) => {
        if (!controller.signal.aborted)
          console.error("Failed to load channel types:", reason);
      });
    return () => controller.abort();
  }, [agentId]);

  useEffect(() => {
    if (!loading && !error) {
      const available = new Set(sessions.map((row) => row.id));
      setSelected((prev) =>
        Array.from(prev).every((id) => available.has(id))
          ? prev
          : new Set([...prev].filter((id) => available.has(id))),
      );
      setFailure((prev) => {
        if (!prev || prev.ids.every((id) => available.has(id))) return prev;
        const ids = prev.ids.filter((id) => available.has(id));
        return ids.length ? { ...prev, ids } : null;
      });
    }
    if (error) setDecision(null);
  }, [loading, error, sessions]);

  const focus = (target: HTMLElement | null = trigger.current) =>
    requestAnimationFrame(() => {
      if (!content.current) return;
      const next =
        target?.isConnected && !target.matches(":disabled")
          ? target
          : content.current.querySelector<HTMLElement>("input");
      next?.focus({ preventScroll: true });
    });
  const top = () => content.current?.parentElement?.scrollTo({ top: 0 });
  const restart = () => {
    setPage(1);
    setLimit(MOBILE_PAGE_SIZE);
    top();
  };
  const change = (next: string, filters: Scope) => {
    filter(next, filters);
    restart();
  };
  const reset = () => {
    change("", EMPTY);
    focus(null);
  };
  const exit = () => {
    setChoosing(false);
    setSelected(new Set());
    setFailure(null);
  };
  const restoreList = () => {
    requestAnimationFrame(() => {
      const area = content.current;
      if (!area) return;
      const bounds = area.parentElement!.getBoundingClientRect();
      const item = Array.from(
        area.querySelectorAll<HTMLElement>("[data-selected] ." + styles.name),
      ).find((el) => {
        const r = el.getBoundingClientRect();
        return r.top >= bounds.top && r.bottom <= bounds.bottom;
      });
      (item ?? area.querySelector("input"))?.focus();
    });
  };
  const dismissSelection = () => {
    exit();
    restoreList();
  };
  const toggle = (ids: string[], include: boolean) => {
    if (blocked || editing || decision || busy.current) return;
    setChoosing(false);
    const next = new Set(selected);
    ids.forEach((id) => (include ? next.add(id) : next.delete(id)));
    if (!next.size && compact) restoreList();
    if (!batch) setFailure(null);
    setSelected(next);
    if (failure?.batch) {
      const retained = failure.ids.filter((id) => next.has(id));
      setFailure(retained.length ? { ...failure, ids: retained } : null);
    }
  };
  const review = (action: Decision) => {
    if (blocked || !action.ids.length) return;
    setConfirmFailed(false);
    setDecision(action);
  };
  const perform = async (action: Decision) => {
    if (blocked || busy.current) return;
    busy.current = true;
    setPending(true);
    setConfirmFailed(false);
    const { ids, operation } = action;
    let partial: string[] | undefined;
    const failed = (items: string[]) => {
      partial = items.filter((id) => ids.includes(id));
    };
    try {
      const ok = action.batch
        ? operation === "delete"
          ? await catalog.batchDeleteSessions(ids, agentId)
          : await (operation === "archive"
              ? catalog.batchArchiveSessions
              : catalog.batchUnarchiveSessions)(ids, agentId, failed)
        : await (operation === "delete"
            ? catalog.deleteSession
            : operation === "archive"
            ? catalog.archiveSession
            : catalog.unarchiveSession)(ids[0], agentId);
      if (!ok && !partial) {
        if (action.batch || operation === "delete") {
          setConfirmFailed(true);
        } else {
          setFailure(action);
          top();
        }
        return;
      }
      const next = new Set(selected);
      ids.forEach((id) => {
        if (!partial?.includes(id)) next.delete(id);
      });
      setSelected(next);
      setDecision(null);
      if (partial?.length) {
        setFailure({ ...action, ids: partial });
        top();
      } else {
        setFailure((prev) =>
          prev?.ids.some((id) => ids.includes(id)) ? null : prev,
        );
        if (action.batch && !next.size) exit();
      }
      if (action.batch && !next.size) restoreList();
      else focus();
    } finally {
      busy.current = false;
      setPending(false);
    }
  };
  const act = (row: Session, action: RowAction, button: HTMLElement) => {
    if (batch || busy.current) return;
    trigger.current = button;
    if (action === "open") {
      navigate(`/chat/${encodeURIComponent(row.id)}`);
      return;
    }
    if (blocked) return;
    if (action === "edit") {
      setEditing(row.id);
      return;
    }
    setEditing(null);
    const task = { operation: action, ids: [row.id], batch: false };
    if (action === "delete") review(task);
    else void perform(task);
  };
  const finishRename = () => {
    const item = content.current?.querySelector('[data-editing="true"]');
    setEditing(null);
    requestAnimationFrame(() => {
      if (!content.current) return;
      const target = item?.isConnected
        ? item.querySelector<HTMLButtonElement>("." + styles.name)
        : content.current.querySelector("input");
      target?.focus({ preventScroll: true });
    });
  };
  const save = async (name: string) => {
    if (!editing || blocked || busy.current) return;
    busy.current = true;
    setPending(true);
    try {
      if (await catalog.updateSession(editing, { name }, agentId)) {
        finishRename();
      }
    } finally {
      busy.current = false;
      setPending(false);
    }
  };
  const switchTab = (tab: "active" | "archived") => {
    if (tab === activeTab || pending) return;
    top();
    const frame = content.current?.parentElement;
    catalog.setActiveTab(tab);
    requestAnimationFrame(
      () =>
        frame
          ?.querySelector<HTMLElement>('[aria-pressed="true"]')
          ?.focus({ preventScroll: true }),
    );
  };
  const tab = (key: "active" | "archived", label: string, count: number) => (
    <button
      type="button"
      disabled={pending}
      aria-pressed={activeTab === key}
      onClick={() => switchTab(key)}
      onKeyDown={(e) => {
        if (["ArrowLeft", "ArrowRight"].includes(e.key)) {
          e.preventDefault();
          switchTab(archived ? "active" : "archived");
        }
      }}
    >
      {label}
      {(!(loading || error) || activeCount + archivedCount > 0) && (
        <span>{count}</span>
      )}
    </button>
  );
  const batchButton =
    compact && !batch ? (
      <button
        className={styles.control}
        disabled={!!editing || blocked || !shown.length}
        onClick={() => {
          setChoosing(true);
          setFailure(null);
          requestAnimationFrame(
            () =>
              content.current
                ?.querySelector<HTMLInputElement>("[data-selected] input")
                ?.focus({ preventScroll: true }),
          );
        }}
      >
        <ListChecks size={16} />
        {t("sessions.select")}
      </button>
    ) : null;
  const sort = (
    <SortMenu
      archived={archived}
      order={order}
      compact={compact}
      change={(next) => {
        setOrder(next);
        restart();
      }}
    />
  );
  const bar = (
    <SelectionBar
      compact={compact}
      archived={archived}
      batch={batch}
      blocked={blocked || !!editing}
      pending={pending}
      picked={picked}
      total={shown.length}
      count={selected.size}
      outside={outside}
      sort={sort}
      toggle={(include) =>
        toggle(
          shown.map((row) => row.id),
          include,
        )
      }
      review={(operation, button) => {
        trigger.current = button;
        review({ operation, ids: [...selected], batch: true });
      }}
      exit={dismissSelection}
    />
  );
  const verb = t(archived ? "sessions.restore" : "sessions.archive.action");
  const hasFilters = scope.channel || scope.user;
  const customOrder = order.field !== mainTime || !order.descending;
  const message = error
    ? t(activeCount + archivedCount ? "sessions.stale" : "sessions.loadFailed")
    : loading
    ? t("sessions.loading")
    : sessions.length
    ? t("sessions.noMatch")
    : t(archived ? "sessions.archive.noArchived" : "sessions.empty");
  const StateIcon = error
    ? TriangleAlert
    : loading
    ? LoaderCircle
    : sessions.length
    ? Search
    : archived
    ? Archive
    : MessageSquare;

  return (
    <CollectionPageShell
      title={t("sessions.title")}
      className={styles.sessionsPage}
      extra={batchButton}
    >
      <div
        className={styles.content}
        ref={content}
        data-compact={compact}
        data-batch={batch}
        onKeyDown={(e) => {
          if (
            e.key === "Escape" &&
            batch &&
            !pending &&
            !e.defaultPrevented &&
            !e.nativeEvent.isComposing &&
            !(e.target as Element).closest(
              'form,[role="dialog"],[role="menu"],[aria-expanded="true"]',
            ) &&
            !decision &&
            !(e.target as Element).closest("." + styles.popover) &&
            !editing
          )
            dismissSelection();
        }}
      >
        <div className={styles.toolbar}>
          <div
            className={styles.tabs}
            role="group"
            aria-label={t("sessions.title")}
          >
            {tab("archived", t("sessions.archivedTab"), archivedCount)}
            {tab("active", t("sessions.activeTab"), activeCount)}
          </div>
          <div className={styles.controls}>
            <FilterBar
              filterTitle={title}
              filterUserId={scope.user}
              filterChannel={scope.channel}
              uniqueChannels={options}
              onTitleChange={(next) => change(next, scope)}
              onApply={(filters) => change(title, filters)}
            />
            {compact && sort}
          </div>
        </div>
        {(hasFilters || customOrder) && (
          <div className={styles.chips}>
            {scope.user && (
              <button onClick={() => change(title, { ...scope, user: "" })}>
                {t("sessions.userId")} · {scope.user}
                <X size={14} />
              </button>
            )}
            {scope.channel && (
              <button onClick={() => change(title, { ...scope, channel: "" })}>
                {getChannelLabel(scope.channel, t)}
                <X size={14} />
              </button>
            )}
            {hasFilters && (
              <button onClick={() => change(title, EMPTY)}>
                {t("tools.clearFilters")}
              </button>
            )}
            {customOrder && (
              <button
                onClick={() => {
                  setOrder({ field: mainTime, descending: true });
                  restart();
                }}
              >
                {t(timeLabels[order.field])} {order.descending ? "↓" : "↑"}
                <X size={14} />
              </button>
            )}
          </div>
        )}
        {!compact && batch && !results.length && bar}
        {(loading || error || !results.length) && (
          <div
            role={error ? "alert" : "status"}
            className={results.length ? styles.warning : styles.state}
          >
            <StateIcon
              size={results.length ? 18 : 30}
              className={loading ? styles.spin : undefined}
            />
            <strong>{message}</strong>
            {error ? (
              <button
                className={styles.control}
                onClick={async (event) => {
                  const retry = event.currentTarget;
                  await catalog.refreshSessions();
                  requestAnimationFrame(() => {
                    // A slow retry must not steal focus from another control.
                    if (
                      document.activeElement === document.body ||
                      document.activeElement === retry
                    ) {
                      content.current
                        ?.querySelector("input")
                        ?.focus({ preventScroll: true });
                    }
                  });
                }}
              >
                {t("common.retry")}
              </button>
            ) : (
              !loading &&
              (sessions.length ? (
                <button className={styles.control} onClick={reset}>
                  {t("tools.clearFilters")}
                </button>
              ) : (
                <button
                  className={styles.control}
                  onClick={() => switchTab(archived ? "active" : "archived")}
                >
                  {t(archived ? "sessions.activeTab" : "sessions.archivedTab")}
                </button>
              ))
            )}
          </div>
        )}
        {failure && !error && (
          <div role="alert" className={styles.warning}>
            <TriangleAlert size={18} />
            {failure.batch
              ? t("sessions.selectedItems", { count: failure.ids.length })
              : sessions.find((r) => r.id === failure.ids[0])?.name ||
                failure.ids[0]}{" "}
            · {t("sessions.failed")}
            <button
              className={styles.control}
              disabled={blocked}
              onClick={(event) => {
                trigger.current = event.currentTarget;
                if (failure.batch) review(failure);
                else void perform(failure);
              }}
            >
              {t("common.retry")} · {verb}
            </button>
          </div>
        )}
        {results.length > 0 && (
          <>
            {!compact && bar}
            <section aria-label={t("sessions.title")} className={styles.list}>
              {shown.map((row) => (
                <SessionRow
                  key={row.id}
                  row={row}
                  hint={hints.get(row.id)}
                  owner={owner}
                  field={order.field}
                  rename={
                    editing === row.id
                      ? { saving: pending, save, cancel: finishRename }
                      : undefined
                  }
                  compact={compact}
                  selectionDisabled={!!editing}
                  batch={batch}
                  checked={selected.has(row.id)}
                  blocked={blocked}
                  failed={!!failure?.ids.includes(row.id)}
                  toggle={() => toggle([row.id], !selected.has(row.id))}
                  act={(action, button) => act(row, action, button)}
                />
              ))}
            </section>
            <div className={styles.paging}>
              {compact && limit < results.length ? (
                <button
                  className={styles.control}
                  onClick={() => {
                    const firstNew = limit;
                    setLimit(limit + MOBILE_PAGE_SIZE);
                    requestAnimationFrame(
                      () =>
                        content.current
                          ?.querySelectorAll<HTMLElement>(
                            batch ? "[data-selected] input" : "." + styles.name,
                          )
                          ?.[firstNew]?.focus({ preventScroll: true }),
                    );
                  }}
                >
                  <ChevronDown size={16} />
                  {t("common.loadMore")} · {limit} / {results.length}
                </button>
              ) : (
                <span>
                  {t("sessions.totalItems", { count: results.length })}
                </span>
              )}
              {!compact && (
                <Pagination
                  hideOnSinglePage
                  showSizeChanger={false}
                  current={current}
                  total={results.length}
                  pageSize={PAGE_SIZE}
                  onChange={(next) => {
                    setPage(next);
                    top();
                  }}
                />
              )}
            </div>
          </>
        )}
        {compact && batch && bar}
      </div>
      {decision && (
        <SessionConfirmation
          owner={owner}
          rows={sessions}
          results={results}
          hints={hints}
          decision={decision}
          failed={confirmFailed}
          busy={pending}
          close={() => {
            setDecision(null);
            focus();
          }}
          confirm={() => void perform(decision)}
        />
      )}
    </CollectionPageShell>
  );
}
