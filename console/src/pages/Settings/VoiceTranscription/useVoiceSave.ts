import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  useReducer,
} from "react";
import { useAutoSave } from "@/hooks/useAutoSave";
import { useAgentStore } from "@/stores/agentStore";
import {
  supportsVoiceField,
  useVoiceTranscription,
  type VoiceChanges,
  type VoiceField as Field,
} from "./useVoiceTranscription";
import { useAppMessage } from "@/hooks/useAppMessage";
import { useTranslation } from "react-i18next";

type Input = { value: string; author: symbol; failed?: boolean };

// A returning page can observe an unfinished save. Only a live editor
// may retry its own failed inputs. No settings survive the last flush.
function createQueue() {
  return {
    confirmed: {} as VoiceChanges,
    inputs: new Map<Field, Input>(),
    listeners: new Map<symbol, () => void>(),
    writing: undefined as Promise<void> | undefined,
    writer: undefined as symbol | undefined,
    error: undefined as symbol | undefined,
  };
}
const queues = new Map<string, ReturnType<typeof createQueue>>();

type Phase = "idle" | "pending" | "saving" | "saved" | "error" | "retrying";

function denied(error: unknown) {
  return (
    error &&
    typeof error === "object" &&
    "status" in error &&
    (error.status === 401 || error.status === 403)
  );
}

export function useVoiceSave(owner: string) {
  const { message } = useAppMessage();
  const { t } = useTranslation();
  const [queue] = useState(() => queues.get(owner) ?? createQueue());
  const [author] = useState(() => Symbol());
  const [, render] = useReducer((n: number) => n + 1, 0);
  const publish = () => queue.listeners.forEach((listener) => listener());
  const draft = { ...queue.confirmed };
  for (const [key, input] of queue.inputs) {
    if (!input.failed || input.author === author) draft[key] = input.value;
  }
  const settings = useVoiceTranscription(draft);
  const blocked = settings.isWhisperApi && !settings.selectedProviderId;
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
  const mounted = useRef(true);
  const revoked = useRef(false);
  const retrying = useRef<Set<Input>>();
  const editor = () => {
    const radio = field.current === "mode" || field.current === "type";
    return scope.current?.querySelector<HTMLInputElement>(
      `[data-voice-field="${field.current}"] input${radio ? ":checked" : ""}`,
    );
  };

  // A field remains in the queue until its own write settles. Replacing
  // the input object makes a newer edit distinct even when values match.
  const owns = () =>
    !revoked.current &&
    queues.get(owner) === queue &&
    useAgentStore.getState().selectedAgent === owner;

  const { schedule, flush, discard } = useAutoSave(async () => {
    if (!owns() || queue.writer !== author) return true;
    if (blocked) {
      queue.writer = undefined;
      return true;
    }
    while (queue.writing) await queue.writing;
    if (!owns() || queue.writer !== author) return true;
    queue.writer = undefined;
    // One click permits a single attempt for the selected input versions.
    // A subsequent edit may run before the outer flush promise resolves.
    const retry = retrying.current;
    const sent = new Map<Field, Input>();
    const changes = { ...queue.confirmed };
    const omit = new Set<Field>();
    for (const [key, input] of queue.inputs) {
      if (input.failed && !retry?.has(input)) omit.add(key);
      else {
        sent.set(key, input);
        changes[key] = input.value;
      }
    }
    retry?.clear();
    if (mounted.current) setPhase(retry ? "retrying" : "saving");
    queue.writing = settings
      .handleSave(true, changes, omit, (results) => {
        if (!owns()) return;
        let rejected = false;
        let forbidden = false;
        for (const [key, result] of results) {
          const input = sent.get(key);
          if (result.status === "fulfilled") {
            queue.confirmed[key] = result.value;
            if (input && queue.inputs.get(key) === input)
              queue.inputs.delete(key);
          } else {
            rejected = true;
            forbidden ||= !!denied(result.reason);
            if (input) input.failed = true;
          }
        }
        // An inactive provider can leave model/provider edits unsent.
        // Only a matching successful receipt may consume an input.
        for (const [key, input] of sent)
          if (!results.has(key)) input.failed = true;
        // A denial cancels the queued follow-up too, including one scheduled
        // by a new page. A later explicit edit or retry gets a fresh attempt.
        if (forbidden) {
          queue.writer = undefined;
          for (const input of queue.inputs.values()) input.failed = true;
        }
        const failed = [...queue.inputs.values()].find((input) => input.failed);
        queue.error = failed?.author ?? (rejected ? author : undefined);
        if (queue.error && !queue.listeners.size && !queue.writer)
          message.error(t("common.autoSaveFailed"));
        if (mounted.current && !queue.writer) {
          if (!queue.error && issue.current?.contains(document.activeElement))
            editor()?.focus();
          setPhase(queue.error ? "idle" : "saved");
        }
      })
      .finally(() => {
        queue.writing = undefined;
        if (owns()) publish();
      });
    await queue.writing;
    return true;
  });

  useLayoutEffect(() => {
    mounted.current = true;
    queues.set(owner, queue);
    queue.listeners.set(author, render);
    const revoke = () => {
      revoked.current = true;
      if (queues.get(owner) === queue) queues.delete(owner);
      discard();
    };
    window.addEventListener("qwenpaw:auth-changed", revoke);
    const unsubscribe = useAgentStore.subscribe((next) => {
      if (next.selectedAgent !== owner) revoke();
    });
    return () => {
      mounted.current = false;
      queue.listeners.delete(author);
      if (useAgentStore.getState().selectedAgent !== owner) revoke();
      void flush().finally(() => {
        if (
          !queue.listeners.size &&
          !queue.writing &&
          queues.get(owner) === queue
        )
          queues.delete(owner);
        unsubscribe();
        window.removeEventListener("qwenpaw:auth-changed", revoke);
      });
    };
  }, [owner, author, queue, discard, flush]);
  const mine = [...queue.inputs].filter(
    ([, input]) => input.failed && input.author === author,
  );
  const eligible = mine.filter(([key]) =>
    supportsVoiceField(settings.providerType, key),
  );
  const inactive = eligible.length !== mine.length;
  const canRetry = !inactive || eligible.length > 0;
  const reload = !!queue.error && queue.error !== author && !mine.length;
  const status = queue.error && phase !== "retrying" ? "error" : phase;
  useLayoutEffect(() => {
    if (status !== "error") return;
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
  }, [status]);

  function change(target: Field) {
    return (value: string) => {
      if (!owns()) return;
      queue.writer = author;
      queue.inputs.set(target, { value, author });
      field.current = target;
      setPhase("pending");
      publish();
      schedule();
    };
  }
  async function retry() {
    if (retrying.current || !owns()) return;
    if (reload) {
      if (queue.writer || queue.writing) return;
      for (const [key, input] of queue.inputs) {
        if (input.failed && !queue.listeners.has(input.author))
          queue.inputs.delete(key);
      }
      queue.error = undefined;
      queue.confirmed = {};
      publish();
      await settings.fetchSettings();
      return;
    }
    if (!canRetry) return;
    retrying.current = new Set(eligible.map(([, input]) => input));
    queue.writer = author;
    try {
      schedule();
      await flush();
    } finally {
      retrying.current = undefined;
    }
  }
  return {
    scope,
    issue,
    settings,
    blocked,
    reload,
    inactive,
    canRetry,
    refreshingBlocked: reload && !!(queue.writer || queue.writing),
    phase: status,
    change,
    retry,
    atMode: field.current === "mode" || !settings.showProviderSection,
  };
}
