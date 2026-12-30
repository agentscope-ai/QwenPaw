import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { chatApi } from "../../api/modules/chat";
import { createClientMessageId as createLocalId } from "../../utils/clientMessageId";
import type { ChatResolution, ChatSpec } from "../../api/types/chat";
import { hasChatIdentity } from "../conversation/domain/chatIdentity";
import type { ConversationTarget } from "../conversation/runtime/activation";

function targetFor({ agent_id, chat }: ChatResolution): ConversationTarget {
  return {
    kind: "chat",
    session: {
      agentId: agent_id,
      chatId: chat.id,
      runtimeSessionId: chat.session_id,
      userId: chat.user_id,
      channel: chat.channel,
    },
  };
}

/** Resolves identity only. History and execution belong to the mounted page. */
export function useConversationRoute(
  reference: string | undefined,
  agentId: string,
  preferredAgentId?: string,
  draftVisit?: string,
) {
  const [attempt, setAttempt] = useState(0);
  const persisted = reference && reference !== "new" ? reference : undefined;
  const visit = useMemo(
    () => ({ persisted, agentId, preferredAgentId, draftVisit, attempt }),
    [persisted, agentId, preferredAgentId, draftVisit, attempt],
  );
  const current = useRef(visit);
  const request = useRef<AbortController>();
  useLayoutEffect(() => {
    current.current = visit;
  }, [visit]);
  const draft = useMemo<ConversationTarget>(
    () => ({
      kind: "new",
      agentId: visit.agentId,
      draftId: createLocalId(),
    }),
    [visit],
  );
  const [result, setResult] = useState<{
    visit: typeof visit;
    resolution?: ChatResolution;
    error?: unknown;
  }>();
  const [adopted, setAdopted] = useState<{
    visit: typeof visit;
    resolution: ChatResolution;
  }>();
  const adoption =
    adopted &&
    adopted.resolution.agent_id === agentId &&
    adopted.visit.preferredAgentId === preferredAgentId &&
    (adopted.visit === visit || persisted === adopted.resolution.chat.id)
      ? adopted
      : undefined;
  // A resolved deep link can synchronize the agent and then replace its
  // runtime alias with the confirmed chat ID. Neither step is a new lookup.
  const ownershipSync = Boolean(
    result?.resolution &&
      result.visit !== visit &&
      result.visit.attempt === attempt &&
      result.visit.preferredAgentId === preferredAgentId &&
      result.resolution.agent_id === agentId &&
      ((result.visit.persisted === persisted &&
        result.visit.agentId !== agentId) ||
        (result.visit.persisted !== persisted &&
          result.resolution.chat.id === persisted)),
  );
  // Only an immediately adjacent ownership/URL update can reuse a result.
  // Reset it with the visit, before the host redirects on an agent change.
  // A passive reset would render that new agent with the departing URL.
  if (result && result.visit !== visit) {
    setResult(ownershipSync ? { ...result, visit } : undefined);
  }
  const hasResult = result?.visit === visit;
  useEffect(() => {
    if (!adoption) setAdopted(undefined);
    if (!persisted || adoption || ownershipSync || hasResult) return;
    const controller = new AbortController();
    request.current = controller;
    void chatApi
      .resolveChat(persisted, {
        currentAgentId: preferredAgentId || agentId,
        signal: controller.signal,
      })
      .then(
        (resolution) => {
          if (controller.signal.aborted || current.current !== visit) return;
          if (
            typeof resolution?.agent_id !== "string" ||
            !resolution.agent_id.trim() ||
            !hasChatIdentity(resolution.chat) ||
            // Only the resolver may disambiguate a runtime alias. Never
            // publish a chat unrelated to either supported reference.
            (resolution.chat.id !== persisted &&
              resolution.chat.session_id !== persisted)
          ) {
            setResult({
              visit,
              error: new Error("Invalid conversation identity"),
            });
            return;
          }
          setResult({ visit, resolution });
        },
        (error: unknown) => {
          if (!controller.signal.aborted && current.current === visit)
            setResult({ visit, error });
        },
      );
    return () => {
      controller.abort();
      if (request.current === controller) request.current = undefined;
    };
  }, [
    visit,
    persisted,
    agentId,
    preferredAgentId,
    adoption,
    ownershipSync,
    hasResult,
  ]);
  const adoptCreated = useCallback(
    (chat: ChatSpec) => {
      if (current.current !== visit || persisted || !hasChatIdentity(chat))
        return false;
      request.current?.abort();
      setAdopted({ visit, resolution: { agent_id: agentId, chat } });
      return true;
    },
    [visit, persisted, agentId],
  );
  const retry = useCallback(() => setAttempt((value) => value + 1), []);
  const resolved =
    adoption?.resolution ??
    (result?.visit === visit || ownershipSync ? result?.resolution : undefined);
  return {
    target: resolved ? targetFor(resolved) : !persisted ? draft : undefined,
    chat: resolved?.chat,
    error: result?.visit === visit ? result.error : undefined,
    resolving: Boolean(persisted && !resolved && result?.visit !== visit),
    retry,
    adoptCreated,
  };
}
