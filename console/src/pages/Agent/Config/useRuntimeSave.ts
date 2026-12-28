import { useCallback, useLayoutEffect, useRef, useState } from "react";
import { useAutoSave } from "@/hooks/useAutoSave";

type SaveState = "idle" | "draft" | "saving" | "saved" | "failed" | "invalid";

// The shared queue owns debounce, serialization, retry and navigation.
// Report only the revision the user can still see.
export function useRuntimeSave(
  save: () => Promise<void | boolean>,
  restored = false,
) {
  const mounted = useRef(false);
  useLayoutEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const revision = useRef(0);
  const [state, setState] = useState<SaveState>("idle");
  const { schedule, flush, discard } = useAutoSave(async () => {
    const current = revision.current;
    setState("saving");
    try {
      const result = await save();
      if (current === revision.current)
        setState(result === false ? "invalid" : "saved");
      return result;
    } catch {
      if (current === revision.current) {
        setState("failed");
        // The target owns recovery. Do not leave a retry closure on a
        // previous editor or retry implicitly during its cleanup.
        discard();
      }
      return false;
    }
  });
  const status = restored && state === "idle" ? "failed" : state;
  const retrying = useRef(false);
  const flushLatest = useCallback(async () => {
    if (status !== "failed" || retrying.current) return flush();
    if (!mounted.current) return false;
    retrying.current = true;
    schedule();
    try {
      return await flush();
    } finally {
      retrying.current = false;
    }
  }, [status, schedule, flush]);
  const edit = useCallback(() => {
    revision.current++;
    setState("draft");
    schedule();
  }, [schedule]);
  const resetFailure = useCallback(
    () => setState((current) => (current === "failed" ? "idle" : current)),
    [],
  );
  return {
    resetFailure,
    state: status,
    edit,
    flush: flushLatest,
    drain: flush,
  };
}
