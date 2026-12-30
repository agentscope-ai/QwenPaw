import {
  useCodingTabsStore,
  type EditorTab,
  type PendingDiff,
} from "../../stores/codingTabsStore";
import {
  createContext,
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
} from "react";
import type { ConversationScope } from "./activityGate";
import type { LocalSwitchState } from "./prepareVersionSwitch";

export type ConversationVersionRegistration = (
  scope: ConversationScope,
  read: () => LocalSwitchState,
) => () => void;
export const ConversationVersionReady = createContext<
  ((scope: ConversationScope) => void) | null
>(null);
export const ConversationVersionSlot = createContext<
  | ((node: HTMLDivElement | null, fallback?: HTMLButtonElement | null) => void)
  | null
>(null);
export const ConversationVersionStateContext =
  createContext<ConversationVersionRegistration | null>(null);
export const ConversationSwitchObserver = createContext<
  ((state: LocalSwitchState) => void) | null
>(null);

/** A mounted page reports its own state; the host never reads SDK or editor internals. */
export function useConversationVersionState(
  scope: ConversationScope,
  read: () => LocalSwitchState,
  workspaceScopeKey?: string,
  ready = true,
) {
  const reportReady = useContext(ConversationVersionReady);
  const register = useContext(ConversationVersionStateContext);
  const observeSwitch = useContext(ConversationSwitchObserver);
  const { agentId, chatId } = scope;
  useEffect(() => {
    if (ready) reportReady?.({ agentId, chatId });
  }, [agentId, chatId, ready, reportReady]);
  const files = useRef<{
    key?: string;
    tabs: EditorTab[];
    diffs?: Record<string, PendingDiff>;
    revision: number;
  }>({ tabs: [], revision: 0 });
  const current = useRef(read);
  useLayoutEffect(() => {
    current.current = () => {
      const page = read();
      if (!workspaceScopeKey) return page;
      const store = useCodingTabsStore.getState();
      const tabs = (store.tabsByAgent[workspaceScopeKey] ?? []).filter(
        (tab) => tab.dirty,
      );
      const diffs = store.diffsByAgent[workspaceScopeKey];
      const previous = files.current;
      const changed =
        previous.key !== workspaceScopeKey ||
        previous.diffs !== diffs ||
        previous.tabs.length !== tabs.length ||
        tabs.some((tab, i) => tab !== previous.tabs[i]);
      files.current = {
        key: workspaceScopeKey,
        tabs,
        diffs,
        revision: previous.revision + Number(changed),
      };
      return {
        ...page,
        hasUnsavedFiles: tabs.length > 0 || Object.keys(diffs ?? {}).length > 0,
        workspaceRevision: files.current.revision,
      };
    };
  });
  useLayoutEffect(
    () => register?.({ agentId, chatId }, () => current.current()),
    [register, agentId, chatId],
  );
  useLayoutEffect(() => {
    observeSwitch?.(read());
  });
}
