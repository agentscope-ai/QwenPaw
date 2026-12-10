import { useEffect, useState } from "react";
import type { BenchmarkWeights } from "./types";

export type EvaluationSort = {
  key: "score" | "cost" | "runtime" | "date";
  asc: boolean;
};

/**
 * Leaderboard view settings shared by `/evaluation` and `/evaluation/runs/[id]`.
 *
 * Both routes render their own `Evaluation` instance, so without this the
 * weights and filters picked on the list would be reset on the detail page and
 * the very same run would show a different score there.
 *
 * Module scope rather than storage, on purpose: it survives the client-side
 * navigation between the two routes, is empty on a fresh page load (so the
 * prerendered HTML and the first client render still agree), and is never
 * shared between visitors or browser tabs.
 */
type SharedState = {
  customWeights: BenchmarkWeights | null;
  search: string;
  boardId: string;
  protocol: string;
  onlyFrontier: boolean;
  showHistory: boolean;
  showBreakdown: boolean;
  markerStyle: "dots" | "logos";
  sort: EvaluationSort;
};

const shared: Partial<SharedState> = {};

/** `useState` whose value is kept for the other evaluation route. */
export function useSharedState<K extends keyof SharedState>(
  key: K,
  fallback: SharedState[K],
) {
  const [value, setValue] = useState<SharedState[K]>(
    () => shared[key] ?? fallback,
  );

  useEffect(() => {
    shared[key] = value;
  }, [key, value]);

  return [value, setValue] as const;
}

/**
 * Where the leaderboard was scrolled to when a run was opened, and whether the
 * visitor is coming back through the detail page's back link. Module scope for
 * the same reason as the state above: the list is created afresh on the way
 * back, so a ref inside the component would be empty by then.
 */
export const listScroll = {
  position: null as { top: number; left: number } | null,
  restoreRequested: false,
};
