import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useAutoSave } from "@/hooks/useAutoSave";
import { useAgentStore } from "@/stores/agentStore";

type Field = "mode" | "type" | "provider" | "model";
type Phase = "idle" | "pending" | "saving" | "saved" | "error" | "retrying";

export function useVoiceSave(
  owner: string,
  save: (automatic: boolean) => Promise<void>,
  blocked: boolean,
) {
  const [phase, setPhase] = useState<Phase>("idle");
  useEffect(() => {
    if (phase !== "saved") return;
    const timer = window.setTimeout(
      () => setPhase((current) => (current === "saved" ? "idle" : current)),
      2400,
    );
    return () => window.clearTimeout(timer);
  }, [phase]);
  const scope = useRef<HTMLDivElement>(null);
  const issue = useRef<HTMLDivElement>(null);
  const field = useRef<Field>("mode");
  const revision = useRef(0);
  const mounted = useRef(true);
  const retrying = useRef(false);
  const editor = () => {
    const radio = field.current === "mode" || field.current === "type";
    return scope.current?.querySelector<HTMLInputElement>(
      `[data-voice-field="${field.current}"] input${radio ? ":checked" : ""}`,
    );
  };

  const { schedule, flush, discard } = useAutoSave(async () => {
    const token = revision.current;
    const owns = () => useAgentStore.getState().selectedAgent === owner;
    if (!owns() || blocked) return true;
    const current = () =>
      mounted.current && owns() && revision.current === token;
    if (current()) setPhase(retrying.current ? "retrying" : "saving");
    try {
      await save(true);
      if (current()) {
        if (issue.current?.contains(document.activeElement)) editor()?.focus();
        setPhase("saved");
      }
      return true;
    } catch (error) {
      if (!mounted.current && owns()) throw error;
      if (current()) setPhase("error");
      return false;
    }
  });

  useLayoutEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      if (useAgentStore.getState().selectedAgent !== owner) discard();
      else void flush();
    };
  }, [owner, discard, flush]);

  useLayoutEffect(() => {
    if (phase !== "error") return;
    const viewport = window.visualViewport;
    const reveal = () => {
      const box = issue.current;
      const frame = scope.current;
      const input = editor();
      if (!frame || !box || !input || input !== document.activeElement) return;
      const rect = frame.getBoundingClientRect();
      const top = Math.max(rect.top, viewport?.offsetTop ?? 0);
      const bottom = Math.min(
        rect.bottom,
        (viewport?.offsetTop ?? 0) + (viewport?.height ?? window.innerHeight),
      );
      const control = (input.closest("label") ?? input).getBoundingClientRect();
      if (control.bottom <= top || control.top >= bottom) return;
      const gap = box.getBoundingClientRect().bottom - bottom + 8;
      if (gap > 0) frame.scrollTop += Math.ceil(gap);
    };
    reveal();
    viewport?.addEventListener("resize", reveal);
    return () => viewport?.removeEventListener("resize", reveal);
  }, [phase]);

  function change(target: Field, set: (value: string) => void) {
    return (value: string) => {
      revision.current++;
      field.current = target;
      setPhase("pending");
      set(value);
      schedule();
    };
  }
  async function retry() {
    if (retrying.current) return;
    retrying.current = true;
    try {
      await flush();
    } finally {
      retrying.current = false;
    }
  }
  return {
    scope,
    issue,
    phase,
    change,
    retry,
    atMode: field.current === "mode",
  };
}
