import { settingsOrigin } from "../../SettingsCenter/settingsOrigin";
import { type RefObject, useLayoutEffect, useRef } from "react";
import { useLocation, useNavigate, useNavigationType } from "react-router-dom";
import { useAgentStore } from "@/stores/agentStore";
import type { Collection } from "./skillCollection";

interface Filters {
  searchQuery: string;
  searchTags: string[];
  collection: Collection;
  setSearchQuery: (query: string) => void;
  setSearchTags: (tags: string[]) => void;
}

type Destination = "workspace" | "pool";

// One outstanding trip per window. Never persist queries, selection or commands.
let trip:
  | {
      key: string;
      target: Destination;
      agent: string;
      query: string;
      tags: string[];
      source: string;
      status: string;
      top: number;
      unsubscribe: () => void;
    }
  | undefined;

function forgetTrip() {
  trip?.unsubscribe();
  trip = undefined;
}

export function useSkillMarket(
  target: Destination,
  filters: Filters,
  ready: boolean,
  hasMore: boolean,
  scrollRoot?: RefObject<HTMLDivElement>,
) {
  const navigate = useNavigate();
  const location = useLocation();
  const action = useNavigationType();
  const fallback = useRef<HTMLDivElement>(null);
  const scroller = scrollRoot ?? fallback;
  const pending = useRef<Omit<NonNullable<typeof trip>, "unsubscribe">>();
  const { searchQuery, searchTags, collection, setSearchQuery, setSearchTags } =
    filters;
  const { setSource, setStatus } = collection;

  useLayoutEffect(() => {
    const saved = trip;
    if (!saved) return;
    forgetTrip();
    if (
      action !== "POP" ||
      saved.key !== location.key ||
      saved.target !== target ||
      saved.agent !== useAgentStore.getState().selectedAgent
    )
      return;

    setSearchQuery(saved.query);
    setSearchTags(saved.tags);
    setSource(saved.source);
    setStatus(saved.status);
    pending.current = saved;
  }, [
    action,
    location.key,
    target,
    setSource,
    setStatus,
    setSearchQuery,
    setSearchTags,
  ]);

  // A POP consumes the trip before the first data batch necessarily arrives.
  // Invalidate the remaining offset even if the original agent is reselected.
  useLayoutEffect(() => {
    const saved = pending.current;
    if (!saved) return;
    if (saved.key !== location.key || saved.target !== target) {
      pending.current = undefined;
      return;
    }
    const discard = () => {
      if (pending.current !== saved) return;
      pending.current = undefined;
      // Remove only values still owned by the return trip. A new edit wins.
      if (searchQuery === saved.query) setSearchQuery("");
      if (searchTags === saved.tags) setSearchTags([]);
      if (collection.source === saved.source) setSource("all");
      if (collection.status === saved.status) setStatus("all");
    };
    if (saved.agent !== useAgentStore.getState().selectedAgent) {
      discard();
      return;
    }
    return useAgentStore.subscribe((state) => {
      if (state.selectedAgent !== saved.agent) discard();
    });
  });

  // Both directories key the sentinel by batch size. A restored scroll can
  // keep it intersecting across batches without another threshold crossing.
  // Stop as soon as the saved offset fits, or the new result set is exhausted.
  useLayoutEffect(() => {
    const node = scroller.current;
    const top = pending.current?.top;
    if (!ready || !node || top === undefined) return;
    node.scrollTop = top;
    if (!hasMore || node.scrollTop >= top - 1) {
      pending.current = undefined;
      return;
    }
    const cancel = () => {
      pending.current = undefined;
    };
    const events = ["wheel", "pointerdown", "keydown", "touchstart"];
    events.forEach((name) => node.addEventListener(name, cancel, true));
    return () => {
      events.forEach((name) => node.removeEventListener(name, cancel, true));
    };
  });

  function openMarket() {
    forgetTrip();
    const agent = useAgentStore.getState().selectedAgent;
    trip = {
      key: location.key,
      target,
      agent,
      query: searchQuery,
      tags: searchTags,
      source: collection.source,
      status: collection.status,
      top: scroller.current?.scrollTop ?? 0,
      unsubscribe: useAgentStore.subscribe((state) => {
        if (state.selectedAgent !== agent) forgetTrip();
      }),
    };
    const settings = location.pathname.startsWith("/settings/");
    const path = settings ? "/settings/marketplace" : "/market";
    navigate(path + "?tab=skills&target=" + target, {
      state: settings ? settingsOrigin(location.state) : null,
    });
  }

  return { openMarket, scroller };
}
