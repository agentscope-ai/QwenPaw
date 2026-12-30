import React, {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { Input, Modal, Spin, Tooltip } from "antd";
import type { InputRef } from "antd";
import { VariableSizeList, type ListChildComponentProps } from "react-window";
import { useTranslation } from "react-i18next";
import { useLocation } from "react-router-dom";
import {
  CalendarDays,
  ChevronDown,
  FolderPlus,
  FolderTree,
  List,
} from "lucide-react";
import { SquarePen as SparkNewChatLine } from "lucide-react";
import { getChannelLabel } from "../utils/channel";
import {
  getBackendId,
  useSessionListData,
  type ExtendedChatSession,
} from "./useSidebarSessionListData";
import { getSessionIdFromPath } from "../utils/sessionRoute";
import {
  useSessionListStore,
  syncSessionsGlobal,
  type ExtendedSession,
} from "../stores/sessionListStore";
import { findSessionRowIndex, getDateGroup } from "../utils/sessionGrouping";
import {
  getSessionGroupModePreference,
  setSessionGroupModePreference,
  SESSION_GROUP_MODE_CHANGE_EVENT,
  type SessionGroupMode,
} from "../utils/sessionGroupModePreference";
import {
  groupChats,
  groupChatsByDate,
  findStickyGroupHeaderIndex,
  localizeSystemGroups,
  resolveChatGroupId,
  type ChatDateGroup,
} from "../utils/chatGroups";
import { useCollapsedChatGroups } from "../hooks/useCollapsedChatGroups";
import { useCollapsedDateGroups } from "../hooks/useCollapsedDateGroups";
import { useRevealActiveChatGroup } from "../hooks/useRevealActiveChatGroup";
import { useChatGroups } from "../hooks/useChatGroups";
import SessionItem from "../components/SessionItem";
import SessionGroupHeader from "../components/SessionGroupHeader";
import SessionDateHeader from "../components/SessionDateHeader";
import {
  DraggableSession,
  SessionDropZone,
  SessionGroupDndProvider,
} from "../components/SessionGroupDnd";
import { chatApi } from "../api/modules/chat";
import type { ChatGroup } from "../api/types/chat";
import { useAppMessage } from "../hooks/useAppMessage";
import { useSessionAttention } from "../hooks/useSessionAttention";
import { useAgentStore } from "../stores/agentStore";
import sessionApi from "../pages/Chat/sessionApi";
import { SubagentHistoryPreview } from "../features/conversation/components/SubagentHistoryPreview";
import styles from "./sidebarSessionList.module.less";

/**
 * Fixed row metrics of the virtualized session list. The CSS in
 * sessionItem / SessionGroupHeader / SessionDateHeader must render
 * exactly these outer heights (row = padding + line-height + margin),
 * otherwise the row margin collapses into the next row and adjacent
 * hover/active backgrounds touch.
 */
const SESSION_ROW_HEIGHT = 38;
const GROUP_HEADER_HEIGHT = 36;
// Source chips have 8px top / 2px bottom margins around their 32px height.
const SOURCE_GROUP_HEADER_HEIGHT = 42;
const DATE_HEADER_HEIGHT = 36;

// Keep freshly revealed conversations clickable during react-window's scroll debounce.
const SessionListInner = React.forwardRef<
  HTMLDivElement,
  React.ComponentPropsWithoutRef<"div">
>(function SessionListInner({ style, ...props }, ref) {
  return (
    <div {...props} ref={ref} style={{ ...style, pointerEvents: "auto" }} />
  );
});

/** A flattened row rendered by the virtualized session list. */
type FlatRow =
  | {
      kind: "groupHeader";
      group: ChatGroup;
      count: number;
      collapsed: boolean;
    }
  | {
      kind: "dateHeader";
      dateGroup: ChatDateGroup;
      label: string;
      count: number;
      collapsed: boolean;
    }
  | { kind: "session"; session: ExtendedChatSession; groupId: string };

/**
 * A header-delimited section of the session list: date buckets in
 * date mode, chat groups in source mode, one flat recency list in
 * none mode, and the flat match list while searching.
 */
interface ListSection {
  header: FlatRow | null;
  sessions: ExtendedChatSession[];
  /** Group id stamped on session rows; null resolves per session. */
  groupId: string | null;
  collapsed: boolean;
}

// ── Component ─────────────────────────────────────────────────────────────

/** Data passed to each virtual row */
interface VirtualRowData {
  flatRows: FlatRow[];
  unseenSessionIds: ReadonlySet<string>;
  currentSessionId: string | undefined;
  switchingSessionId: string | null;
  editingSessionId: string | null;
  editValue: string;
  t: ReturnType<typeof useTranslation>["t"];
  handleSessionClick: (sessionId: string) => void;
  handleViewExecution: (
    chatId: string,
    trigger: HTMLButtonElement | null,
  ) => void;
  handleEditStart: (sessionId: string, currentName: string) => void;
  handleDelete: (sessionId: string) => void;
  handleArchiveToggle: (sessionId: string) => void;
  handlePinToggle: (sessionId: string, pinned: boolean) => void;
  handleMove: (sessionId: string, groupId: string) => void;
  handleEditChange: (value: string) => void;
  handleEditSubmit: () => void;
  handleEditCancel: () => void;
  groups: ChatGroup[];
  toggleGroup: (key: string) => void;
  toggleDateGroup: (key: string) => void;
  renameGroup: (groupId: string, name: string) => void;
  pinGroup: (groupId: string, pinned: boolean) => void;
  deleteGroup: (groupId: string) => void;
  moveGroup: (groupId: string, offset: number) => void;
}

// Keep the preview launcher mounted when a background update reorders rows.
function virtualRowKey(index: number, data: VirtualRowData) {
  const row = data.flatRows[index];
  switch (row.kind) {
    case "session":
      return "session:" + (getBackendId(row.session) ?? row.session.id);
    case "groupHeader":
      return "group:" + row.group.id;
    case "dateHeader":
      return "date:" + row.dateGroup;
  }
}

type GroupHeaderRow = Extract<FlatRow, { kind: "groupHeader" }>;

function GroupHeaderContent({
  row,
  data,
}: {
  row: GroupHeaderRow;
  data: VirtualRowData;
}) {
  const movableGroups = data.groups.filter(
    (group) =>
      group.kind !== "cron" &&
      group.kind !== "subagents" &&
      group.pinned === row.group.pinned,
  );
  const groupIndex = movableGroups.findIndex(
    (group) => group.id === row.group.id,
  );
  return (
    <SessionGroupHeader
      group={row.group}
      count={row.count}
      collapsed={row.collapsed}
      canMoveUp={groupIndex > 0}
      canMoveDown={groupIndex >= 0 && groupIndex < movableGroups.length - 1}
      onToggle={() => data.toggleGroup(row.group.id)}
      onRename={(name) => data.renameGroup(row.group.id, name)}
      onPin={(pinned) => data.pinGroup(row.group.id, pinned)}
      onDelete={() => data.deleteGroup(row.group.id)}
      onMoveUp={() => data.moveGroup(row.group.id, -1)}
      onMoveDown={() => data.moveGroup(row.group.id, 1)}
    />
  );
}

/** Virtual list row renderer */
const VirtualRow = React.memo(function VirtualRow({
  index,
  style,
  data,
}: ListChildComponentProps<VirtualRowData>) {
  const row = data.flatRows[index];
  if (!row) return null;

  if (row.kind === "groupHeader") {
    return (
      <SessionDropZone
        id={`group:${row.group.id}`}
        groupId={row.group.id}
        style={style}
      >
        <GroupHeaderContent row={row} data={data} />
      </SessionDropZone>
    );
  }

  if (row.kind === "dateHeader") {
    // Date headers carry no group semantics, so they are not
    // drag-and-drop targets.
    return (
      <div style={style}>
        <SessionDateHeader
          dateGroup={row.dateGroup}
          label={row.label}
          count={row.count}
          collapsed={row.collapsed}
          onToggle={() => data.toggleDateGroup(row.dateGroup)}
        />
      </div>
    );
  }

  const session = row.session;
  const channelKey = session.channel?.trim() || "";
  const channelLabel = channelKey
    ? getChannelLabel(channelKey, data.t)
    : undefined;
  const isEditing = data.editingSessionId === session.id;
  const previewChatId =
    session.source === "subagent" ? getBackendId(session) : null;

  return (
    <SessionDropZone
      id={`session-target:${session.id}`}
      groupId={row.groupId}
      style={style}
    >
      <DraggableSession
        sessionId={session.id!}
        groupId={row.groupId}
        label={session.name || "New Chat"}
      >
        <SessionItem
          sessionId={session.id!}
          name={session.name || "New Chat"}
          updatedAt={session.updatedAt ?? session.createdAt}
          channelKey={channelKey || undefined}
          channelLabel={channelLabel}
          chatStatus={session.status}
          generating={session.generating}
          unseenResult={data.unseenSessionIds.has(session.id)}
          archived={session.archived}
          pinned={session.pinned}
          source={session.source}
          groupId={row.groupId}
          groups={data.groups}
          active={
            session.id === data.currentSessionId ||
            (!!data.currentSessionId &&
              session.realId === data.currentSessionId)
          }
          disabled={false}
          opening={
            session.id === data.switchingSessionId ||
            session.realId === data.switchingSessionId
          }
          editing={isEditing}
          editValue={isEditing ? data.editValue : undefined}
          onClick={data.handleSessionClick}
          onViewExecution={
            previewChatId
              ? (trigger) => data.handleViewExecution(previewChatId, trigger)
              : undefined
          }
          onEdit={data.handleEditStart}
          onDelete={data.handleDelete}
          onArchive={data.handleArchiveToggle}
          onPin={data.handlePinToggle}
          onMove={data.handleMove}
          onEditChange={data.handleEditChange}
          onEditSubmit={data.handleEditSubmit}
          onEditCancel={data.handleEditCancel}
        />
      </DraggableSession>
    </SessionDropZone>
  );
});

export interface SidebarSessionListProps {
  defaultSearchOpen?: boolean;
  hideNewTask?: boolean;
  /** Called when user clicks "New Chat". Provided by parent (Sidebar) which has navigate(). */
  onNewChat?: () => void;
  /** Called when user clicks a session. Provided by parent for direct navigation. */
  onSessionClick?: (sessionId: string) => void;
}

export default function SidebarSessionList({
  defaultSearchOpen = false,
  hideNewTask = false,
  onNewChat,
  onSessionClick: onSessionClickProp,
}: SidebarSessionListProps = {}) {
  const { t } = useTranslation();
  const { message, modal } = useAppMessage();
  const selectedAgent = useAgentStore((state) => state.selectedAgent);
  const [preview, setPreview] = useState<{
    origin: string;
    chatId: string;
    trigger: HTMLButtonElement | null;
  }>();
  // The sidebar can survive an agent change. Drop the previous visit before
  // rendering its drawer again, even if the new list has an identical row.
  if (preview && preview.origin !== selectedAgent) setPreview(undefined);
  const previewChatId = preview?.chatId;
  const historyHeader = useRef<HTMLButtonElement>(null);
  const listViewport = useRef<HTMLDivElement>(null);
  const stickyHeader = useRef<HTMLDivElement>(null);
  const returnTarget = useRef<HTMLButtonElement | null>(null);
  const closePreview = () => {
    returnTarget.current =
      preview?.origin === selectedAgent ? preview.trigger : null;
    setPreview(undefined);
  };
  useLayoutEffect(() => {
    const trigger = returnTarget.current;
    returnTarget.current = null;
    if (preview || !trigger || document.activeElement !== document.body) return;
    // Overscan keeps clipped rows mounted. Avoid focusing an invisible action
    // or scrolling away from the user's current list position.
    const viewport = listViewport.current?.getBoundingClientRect();
    const row = trigger.isConnected ? trigger.getBoundingClientRect() : null;
    const top =
      stickyHeader.current?.getBoundingClientRect().bottom ?? viewport?.top;
    const visible =
      row &&
      viewport &&
      top !== undefined &&
      row.top >= top &&
      row.bottom <= viewport.bottom;
    (visible ? trigger : historyHeader.current)?.focus({ preventScroll: true });
  }, [preview]);
  const location = useLocation();
  const currentSessionId = getSessionIdFromPath(location.pathname) ?? undefined;

  const [searchQuery, setSearchQuery] = useState("");
  const [historyCollapsed, setHistoryCollapsed] = useState(false);
  const [isSessionDragging, setIsSessionDragging] = useState(false);
  /** Sectioning mode — persisted and synced across mounted lists. */
  const [groupMode, setGroupMode] = useState<SessionGroupMode>(
    getSessionGroupModePreference,
  );

  useEffect(() => {
    const syncGroupMode = () => {
      setGroupMode(getSessionGroupModePreference());
    };

    window.addEventListener(SESSION_GROUP_MODE_CHANGE_EVENT, syncGroupMode);
    return () => {
      window.removeEventListener(
        SESSION_GROUP_MODE_CHANGE_EVENT,
        syncGroupMode,
      );
    };
  }, []);

  const handleGroupModeChange = useCallback((mode: SessionGroupMode) => {
    setGroupMode(mode);
    setSessionGroupModePreference(mode);
  }, []);
  /** Collapsed chat groups — persisted so remounts keep the user's state */
  const {
    collapsedGroups,
    toggleGroup,
    expandGroup,
    initializeCollapsedGroups,
  } = useCollapsedChatGroups();
  const { collapsedDateGroups, toggleDateGroup, expandDateGroup } =
    useCollapsedDateGroups();
  const {
    groups: chatGroups,
    createGroup,
    renameGroup,
    pinGroup,
    deleteGroup,
    reorderGroups,
  } = useChatGroups(true);
  const [creatingGroup, setCreatingGroup] = useState(false);
  const [newGroupName, setNewGroupName] = useState("");
  const searchInputRef = useRef<InputRef>(null);
  const groupInputRef = useRef<InputRef>(null);
  const visibleChatGroups = useMemo(
    () =>
      localizeSystemGroups(chatGroups, {
        default: t("chat.groups.uncategorized", "Uncategorized"),
        cron: t("chat.groups.cron", "Scheduled tasks"),
        subagents: t("chat.groups.subagents", "Subagents"),
      }),
    [chatGroups, t],
  );

  const storeSessionsRaw = useSessionListStore((s) => s.sessions);
  const loadFailed = useSessionListStore((s) => s.loadFailed);
  const storeSessions = storeSessionsRaw as ExtendedChatSession[];

  const setSessions = useCallback((sessions: ExtendedChatSession[]) => {
    syncSessionsGlobal(sessions as ExtendedSession[]);
  }, []);

  /**
   * Session click: prefer injected callback (direct navigate from Sidebar),
   * fall back to DOM event for backward compat when used standalone.
   */
  const onSessionClick = useCallback(
    (sessionId: string) => {
      if (onSessionClickProp) {
        onSessionClickProp(sessionId);
      } else {
        window.dispatchEvent(
          new CustomEvent("qwenpaw:sidebar-select-session", {
            detail: { sessionId },
          }),
        );
      }
    },
    [onSessionClickProp],
  );

  const {
    sortedSessions,
    loading,
    switchingSessionId,
    editingSessionId,
    editValue,
    handleSessionClick,
    handleEditStart,
    handleDelete,
    handleArchiveToggle,
    handlePinToggle,
    handleEditChange,
    handleEditSubmit,
    handleEditCancel,
    refreshSessions,
  } = useSessionListData(storeSessions, setSessions, {
    currentSessionId,
    onSessionClick,
  });

  const confirmDeleteSession = useCallback(
    (sessionId: string) => {
      const session = sortedSessions.find((item) => item.id === sessionId);
      if (!session) return;
      const owner = sessionApi.getActiveOwner();
      modal.confirm({
        title: t("confirmation.deleteSession"),
        content: t("confirmation.deleteConversationHint", {
          name: session.name || t("chat.newChat"),
        }),
        okText: t("confirmation.deleteSession"),
        cancelText: t("common.cancel"),
        okButtonProps: { danger: true },
        autoFocusButton: "cancel",
        onOk: async () => {
          if (!sessionApi.isActiveOwner(owner)) return;
          try {
            await handleDelete(sessionId);
          } catch {
            message.error(t("sessions.deleteFailed"));
          }
        },
      });
    },
    [sortedSessions, modal, t, handleDelete, message],
  );

  const unseenSessionIds = useSessionAttention(
    selectedAgent,
    sortedSessions,
    currentSessionId,
  );

  const handleMove = useCallback(
    async (sessionId: string, groupId: string, expandTarget = true) => {
      const session = storeSessions.find((item) => item.id === sessionId);
      const backendId = session ? getBackendId(session) : null;
      if (!backendId) return;
      try {
        await chatApi.updateChat(backendId, { group_id: groupId });
        await refreshSessions();
        if (expandTarget) expandGroup(groupId);
        const target = visibleChatGroups.find((group) => group.id === groupId);
        message.success(
          t("chat.groups.moveSuccess", "Moved to {{name}}", {
            name: target?.name ?? "",
          }),
        );
      } catch (error) {
        console.error("Failed to move conversation:", error);
        message.error(
          t("chat.groups.moveFailed", "Could not move the conversation"),
        );
      }
    },
    [
      expandGroup,
      message,
      refreshSessions,
      storeSessions,
      t,
      visibleChatGroups,
    ],
  );

  const handleDragMove = useCallback(
    (sessionId: string, groupId: string) => {
      void handleMove(sessionId, groupId, false);
    },
    [handleMove],
  );

  const handleCreateGroup = useCallback(async () => {
    const name = newGroupName.trim();
    if (!name) return;
    await createGroup(name);
    setCreatingGroup(false);
    setNewGroupName("");
  }, [createGroup, newGroupName]);

  const handleDeleteGroup = useCallback(
    (groupId: string) => {
      Modal.confirm({
        title: t("chat.groups.deleteTitle", "Delete this group?"),
        content: t(
          "chat.groups.deleteHint",
          "Conversations will return to their built-in group.",
        ),
        okText: t("confirmation.deleteGroup"),
        okButtonProps: { danger: true },
        autoFocusButton: "cancel",
        onOk: async () => {
          await deleteGroup(groupId);
          await refreshSessions();
        },
      });
    },
    [deleteGroup, refreshSessions, t],
  );

  const handleMoveGroup = useCallback(
    async (groupId: string, offset: number) => {
      const source = chatGroups.find((group) => group.id === groupId);
      if (!source || source.kind === "cron" || source.kind === "subagents") {
        return;
      }
      const movable = chatGroups.filter(
        (group) =>
          group.kind !== "cron" &&
          group.kind !== "subagents" &&
          group.pinned === source.pinned,
      );
      const index = movable.findIndex((group) => group.id === groupId);
      const target = index + offset;
      if (index < 0 || target < 0 || target >= movable.length) return;
      const next = [...chatGroups];
      const sourceIndex = next.findIndex((group) => group.id === groupId);
      const targetIndex = next.findIndex(
        (group) => group.id === movable[target].id,
      );
      [next[sourceIndex], next[targetIndex]] = [
        next[targetIndex],
        next[sourceIndex],
      ];
      await reorderGroups(next.map((group) => group.id));
    },
    [chatGroups, reorderGroups],
  );

  const handleNewChat = useCallback(() => {
    if (onNewChat) {
      onNewChat();
    } else {
      window.dispatchEvent(new CustomEvent("qwenpaw:sidebar-new-chat"));
    }
  }, [onNewChat]);

  const handleOpenCreateGroup = useCallback(() => {
    setHistoryCollapsed(false);
    setSearchQuery("");
    setCreatingGroup(true);
    window.setTimeout(() => groupInputRef.current?.focus(), 0);
  }, []);

  // Filter sessions by search query
  const filteredSessions = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return sortedSessions;
    return sortedSessions.filter((s) =>
      (s.name || "New Chat").toLowerCase().includes(q),
    );
  }, [sortedSessions, searchQuery]);

  const groups = useMemo(() => {
    if (searchQuery.trim()) return null;
    const grouped = groupChats(sortedSessions, visibleChatGroups);
    // A missing or incomplete source catalogue must not hide loaded chats.
    const count = grouped.reduce((sum, row) => sum + row.sessions.length, 0);
    return count === sortedSessions.length ? grouped : null;
  }, [sortedSessions, searchQuery, visibleChatGroups]);

  /**
   * Sections drive the virtual list: one per date bucket (date mode),
   * one per chat group (source mode), or a single flat section (none
   * mode). Every session renders — the virtualized list keeps large
   * histories cheap.
   */
  const sections = useMemo<ListSection[]>(() => {
    if (searchQuery.trim()) {
      if (filteredSessions.length === 0) return [];
      return [
        {
          header: null,
          sessions: filteredSessions,
          groupId: null,
          collapsed: false,
        },
      ];
    }
    if (groupMode === "date") {
      // Three tiers (today / this week / earlier); pinned conversations
      // float to the top of their tier. Empty tiers render nothing.
      const tierOfSession = (session: ExtendedChatSession): ChatDateGroup => {
        const group = getDateGroup(session.updatedAt ?? session.createdAt);
        return group === "today" || group === "week" ? group : "older";
      };
      const ordered = [
        ...sortedSessions.filter((session) => session.pinned),
        ...sortedSessions.filter((session) => !session.pinned),
      ];
      return (["today", "week", "older"] as const)
        .map((tier): ListSection | null => {
          const sessions = ordered.filter(
            (session) => tierOfSession(session) === tier,
          );
          if (sessions.length === 0) return null;
          const collapsed = isSessionDragging || collapsedDateGroups.has(tier);
          return {
            header: {
              kind: "dateHeader" as const,
              dateGroup: tier,
              label: t(`chat.group.${tier}`),
              count: sessions.length,
              collapsed,
            },
            sessions,
            groupId: null,
            collapsed,
          };
        })
        .filter((section): section is ListSection => section !== null);
    }
    if (groupMode === "none" || !groups) {
      const ordered = groupChatsByDate(sortedSessions).flatMap(
        (dateGroup) => dateGroup.sessions,
      );
      if (ordered.length === 0) return [];
      return [
        {
          header: null,
          sessions: ordered,
          groupId: null,
          collapsed: false,
        },
      ];
    }
    // Source mode lists every group, empty ones included: an empty
    // group is still a drop target and a place to move conversations.
    return groups.map(({ group, sessions }) => {
      const collapsed = isSessionDragging || collapsedGroups.has(group.id);
      return {
        header: {
          kind: "groupHeader" as const,
          group,
          count: sessions.length,
          collapsed,
        },
        // Keep the pinned-first, recency-second order the nested date
        // headers used to provide, without rendering the date rows.
        sessions: groupChatsByDate(sessions).flatMap(
          (dateGroup) => dateGroup.sessions,
        ),
        groupId: group.id,
        collapsed,
      };
    });
  }, [
    collapsedDateGroups,
    collapsedGroups,
    filteredSessions,
    groupMode,
    groups,
    isSessionDragging,
    searchQuery,
    sortedSessions,
    t,
  ]);

  /**
   * Group that owns the active session, resolved through `groupChats`
   * so sessions in deleted groups fall back to their source bucket.
   * Mode-independent: it keeps source-mode collapse defaults stable
   * while the list is displayed in none mode.
   */
  const activeGroupId = useMemo(() => {
    if (!currentSessionId || !groups) return null;
    const activeGroup = groups.find(({ sessions }) =>
      sessions.some(
        (session) =>
          session.id === currentSessionId ||
          session.realId === currentSessionId,
      ),
    );
    return activeGroup?.group.id ?? null;
  }, [currentSessionId, groups]);

  const defaultCollapsedGroupIds = useMemo(() => {
    if (!groups) return new Set<string>();

    const expandableGroupIds = new Set(
      groups
        .filter(
          ({ group }) => group.kind !== "cron" && group.kind !== "subagents",
        )
        .map(({ group }) => group.id),
    );
    const recentGroupIds = new Set<string>();
    for (const session of sortedSessions) {
      const groupId = resolveChatGroupId(session);
      if (!expandableGroupIds.has(groupId)) continue;
      recentGroupIds.add(groupId);
      if (recentGroupIds.size === 2) break;
    }
    if (activeGroupId) {
      recentGroupIds.add(activeGroupId);
    }

    // If there are no conversations yet, keep the first two user groups
    // discoverable while leaving fixed system groups collapsed.
    if (recentGroupIds.size === 0) {
      groups
        .filter(
          ({ group }) => group.kind !== "cron" && group.kind !== "subagents",
        )
        .slice(0, 2)
        .forEach(({ group }) => recentGroupIds.add(group.id));
    }

    return new Set(
      groups
        .filter(
          ({ group }) =>
            !recentGroupIds.has(group.id) &&
            (group.kind === "cron" ||
              group.kind === "subagents" ||
              !group.pinned),
        )
        .map(({ group }) => group.id),
    );
  }, [activeGroupId, groups, sortedSessions]);

  useEffect(() => {
    if (loading) return;
    initializeCollapsedGroups(defaultCollapsedGroupIds);
  }, [defaultCollapsedGroupIds, initializeCollapsedGroups, loading]);

  useRevealActiveChatGroup(currentSessionId, sortedSessions, expandGroup);

  // Keep the date section holding the active conversation open.
  useEffect(() => {
    if (!currentSessionId) return;
    const session = sortedSessions.find(
      (item) =>
        item.id === currentSessionId || item.realId === currentSessionId,
    );
    if (!session) return;
    const group = getDateGroup(session.updatedAt ?? session.createdAt);
    const tier = group === "today" || group === "week" ? group : "older";
    expandDateGroup(tier);
  }, [currentSessionId, expandDateGroup, sortedSessions]);

  /** Flatten sections into a single array of rows for virtual list */
  const flatRows = useMemo<FlatRow[]>(() => {
    const rows: FlatRow[] = [];
    for (const section of sections) {
      if (section.header) rows.push(section.header);
      if (section.collapsed) continue;
      for (const session of section.sessions) {
        rows.push({
          kind: "session",
          session,
          groupId: section.groupId ?? resolveChatGroupId(session),
        });
      }
    }
    return rows;
  }, [sections]);

  /** Row height calculator for VariableSizeList */
  const getRowHeight = useCallback(
    (index: number) => {
      const row = flatRows[index];
      if (!row) return SESSION_ROW_HEIGHT;
      if (row.kind === "groupHeader") {
        return row.group.kind === "cron" || row.group.kind === "subagents"
          ? SOURCE_GROUP_HEADER_HEIGHT
          : GROUP_HEADER_HEIGHT;
      }
      return row.kind === "dateHeader"
        ? DATE_HEADER_HEIGHT
        : SESSION_ROW_HEIGHT;
    },
    [flatRows],
  );

  /** Height of the virtual list container */
  const [listHeight, setListHeight] = useState(0);
  const [visibleStartIndex, setVisibleStartIndex] = useState(0);
  const observerRef = useRef<ResizeObserver | null>(null);
  const listRef = useRef<VariableSizeList>(null);

  useEffect(() => {
    if (isSessionDragging) listRef.current?.scrollTo(0);
  }, [isSessionDragging]);

  /** Reset virtual list cache when flatRows change */
  useEffect(() => {
    listRef.current?.resetAfterIndex(0);
  }, [flatRows]);

  // Source groups may arrive after the flat fallback. Reveal once per
  // layout and conversation, without pulling users back on every poll.
  const layout = groupMode === "source" && !groups ? "none" : groupMode;
  const lastReveal = useRef<{ id: string; layout: SessionGroupMode } | null>(
    null,
  );
  useEffect(() => {
    const list = listRef.current;
    if (!currentSessionId || !list || historyCollapsed || searchQuery.trim()) {
      lastReveal.current = null;
      return;
    }
    const previous = lastReveal.current;
    if (previous?.id === currentSessionId && previous.layout === layout) return;
    const index = findSessionRowIndex(flatRows, currentSessionId);
    if (index < 0) return;
    list.scrollToItem(index, "smart");
    lastReveal.current = { id: currentSessionId, layout };
  }, [
    currentSessionId,
    flatRows,
    historyCollapsed,
    layout,
    listHeight,
    searchQuery,
  ]);

  /** Callback ref: attach a ResizeObserver to measure list container height */
  const listWrapperRef = useCallback((node: HTMLDivElement | null) => {
    if (observerRef.current) {
      observerRef.current.disconnect();
      observerRef.current = null;
    }
    if (!node) return;
    const observer = new ResizeObserver((entries) => {
      for (const entry of entries) {
        const height = entry.contentRect.height;
        if (height > 0) setListHeight(height);
      }
    });
    observer.observe(node);
    observerRef.current = observer;
    const initialHeight = node.clientHeight;
    if (initialHeight > 0) setListHeight(initialHeight);
  }, []);

  /** Data passed to each virtual row */
  const virtualListData = useMemo(
    () => ({
      flatRows,
      unseenSessionIds,
      currentSessionId,
      switchingSessionId,
      editingSessionId,
      editValue,
      t,
      handleSessionClick,
      handleViewExecution: (
        chatId: string,
        trigger: HTMLButtonElement | null,
      ) => setPreview({ origin: selectedAgent, chatId, trigger }),
      handleEditStart,
      handleDelete: confirmDeleteSession,
      handleArchiveToggle,
      handlePinToggle,
      handleMove,
      handleEditChange,
      handleEditSubmit,
      handleEditCancel,
      toggleGroup,
      toggleDateGroup,
      groups: visibleChatGroups,
      renameGroup,
      pinGroup,
      deleteGroup: handleDeleteGroup,
      moveGroup: handleMoveGroup,
    }),
    [
      selectedAgent,
      flatRows,
      unseenSessionIds,
      currentSessionId,
      switchingSessionId,
      editingSessionId,
      editValue,
      t,
      handleSessionClick,
      handleEditStart,
      confirmDeleteSession,
      handleArchiveToggle,
      handlePinToggle,
      handleMove,
      handleEditChange,
      handleEditSubmit,
      handleEditCancel,
      toggleGroup,
      toggleDateGroup,
      visibleChatGroups,
      renameGroup,
      pinGroup,
      handleDeleteGroup,
      handleMoveGroup,
    ],
  );

  const stickyGroupRow = useMemo<GroupHeaderRow | null>(() => {
    if (searchQuery.trim() || isSessionDragging) return null;
    const index = findStickyGroupHeaderIndex(flatRows, visibleStartIndex);
    return index === null ? null : (flatRows[index] as GroupHeaderRow);
  }, [flatRows, isSessionDragging, searchQuery, visibleStartIndex]);

  return (
    <div
      className={`${styles.sessionList} ${
        defaultSearchOpen ? styles.primarySidebar : ""
      }`}
    >
      {/* Sticky history header and compact actions. */}
      {previewChatId && (
        <SubagentHistoryPreview
          key={previewChatId}
          chatId={previewChatId}
          onClose={closePreview}
        />
      )}
      <div className={styles.sessionListHeader}>
        <div className={styles.historyHeaderRow}>
          <button
            ref={historyHeader}
            className={styles.historyHeader}
            type="button"
            aria-expanded={!historyCollapsed}
            onClick={() => setHistoryCollapsed((c) => !c)}
          >
            <span className={styles.historyLabel}>
              {t("chat.conversationHistory", "Conversation History")}
            </span>
            <span
              className={styles.historyChevron}
              style={{
                transform: historyCollapsed ? "rotate(-90deg)" : "rotate(0deg)",
              }}
            >
              <ChevronDown size={12} />
            </span>
          </button>
          <div className={styles.historyActions}>
            {!hideNewTask && (
              <Tooltip title={t("chat.newTask", "New task")}>
                <button
                  type="button"
                  className={styles.historyAction}
                  aria-label={t("chat.newTask", "New task")}
                  onClick={handleNewChat}
                >
                  <SparkNewChatLine size={18} />
                </button>
              </Tooltip>
            )}
            {groupMode === "source" && (
              <button
                type="button"
                className={styles.historyAction}
                data-press
                aria-label={t("chat.groups.create", "New group")}
                title={t("chat.groups.create", "New group")}
                onClick={handleOpenCreateGroup}
              >
                <FolderPlus size={16} />
              </button>
            )}
            <button
              type="button"
              className={styles.historyAction}
              data-press
              data-group-mode={groupMode}
              aria-label={t(
                `chat.sessionPanel.${
                  groupMode === "date"
                    ? "groupByTime"
                    : groupMode === "source"
                    ? "groupBySource"
                    : "groupByNone"
                }`,
                groupMode === "date"
                  ? "By time"
                  : groupMode === "source"
                  ? "By source"
                  : "No grouping",
              )}
              title={t(
                `chat.sessionPanel.${
                  groupMode === "date"
                    ? "groupByTime"
                    : groupMode === "source"
                    ? "groupBySource"
                    : "groupByNone"
                }`,
                groupMode === "date"
                  ? "By time"
                  : groupMode === "source"
                  ? "By source"
                  : "No grouping",
              )}
              onClick={() =>
                handleGroupModeChange(
                  groupMode === "date"
                    ? "source"
                    : groupMode === "source"
                    ? "none"
                    : "date",
                )
              }
            >
              {groupMode === "date" ? (
                <CalendarDays size={16} />
              ) : groupMode === "source" ? (
                <FolderTree size={16} />
              ) : (
                <List size={16} />
              )}
            </button>
          </div>
        </div>

        {!historyCollapsed && (
          <div className={styles.searchContainer}>
            {!creatingGroup && (
              <Input
                ref={searchInputRef}
                size="small"
                allowClear
                placeholder={t(
                  "chat.sessionPanel.searchConversations",
                  "Search…",
                )}
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                className={styles.searchInput}
              />
            )}
            {creatingGroup && (
              <Input
                ref={groupInputRef}
                size="small"
                className={styles.groupInput}
                placeholder={t("chat.groups.namePlaceholder", "Group name")}
                value={newGroupName}
                onChange={(event) => setNewGroupName(event.target.value)}
                onPressEnter={() => void handleCreateGroup()}
                onBlur={() => {
                  if (!newGroupName.trim()) setCreatingGroup(false);
                }}
              />
            )}
          </div>
        )}
      </div>

      {/* Session list */}
      {!historyCollapsed && (
        <div className={styles.scroll} ref={listWrapperRef}>
          {loading && sortedSessions.length === 0 && (
            <div className={styles.loadingState}>
              <Spin size="small" />
            </div>
          )}
          {!loading && sortedSessions.length === 0 && (
            <div className={styles.emptyState}>
              {loadFailed ? (
                <button type="button" onClick={() => void refreshSessions()}>
                  {t("sessions.loadFailed")}
                </button>
              ) : (
                t("chat.sessionPanel.noConversations", "No conversations")
              )}
            </div>
          )}
          {!loading && sortedSessions.length > 0 && flatRows.length === 0 && (
            <div className={styles.emptyState}>
              {t(
                "chat.sessionPanel.noMatchingConversations",
                "No matching conversations",
              )}
            </div>
          )}

          {flatRows.length > 0 && listHeight > 0 && (
            <SessionGroupDndProvider
              onMove={handleDragMove}
              onDragStateChange={setIsSessionDragging}
            >
              {stickyGroupRow && (
                <div ref={stickyHeader} className={styles.stickyGroupHeader}>
                  <GroupHeaderContent
                    row={stickyGroupRow}
                    data={virtualListData}
                  />
                </div>
              )}
              <VariableSizeList
                ref={listRef}
                outerRef={listViewport}
                innerElementType={SessionListInner}
                height={listHeight}
                width="100%"
                itemCount={flatRows.length}
                itemSize={getRowHeight}
                itemData={virtualListData}
                itemKey={virtualRowKey}
                overscanCount={10}
                onItemsRendered={({ visibleStartIndex: nextIndex }) =>
                  setVisibleStartIndex(nextIndex)
                }
              >
                {VirtualRow}
              </VariableSizeList>
            </SessionGroupDndProvider>
          )}
        </div>
      )}
    </div>
  );
}
