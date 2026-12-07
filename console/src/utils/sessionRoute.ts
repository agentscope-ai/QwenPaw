import { isRemoteAgentKey } from "../features/remote-agents/agentKey";

export function getSessionIdFromPath(pathname: string): string | undefined {
  const match = pathname.match(/^\/chat\/(.+)$/);
  if (!match) return undefined;
  try {
    return decodeURIComponent(match[1]);
  } catch {
    return match[1];
  }
}

export const CHAT_BASE_PATH = "/chat";

/** Query parameter naming the agent a Chat link belongs to. */
export const CHAT_AGENT_PARAM = "agent";

/**
 * Keep a Chat link's owner in its search string. Remote agents' Chats always
 * name their service and agent, so the link (and history, refresh or a copy)
 * never depends on the agent selected later; a link without one stays local,
 * as every existing link is.
 */
export function chatAgentSearch(
  search: string,
  agentId?: string | null,
): string {
  const params = new URLSearchParams(search);
  if (agentId && isRemoteAgentKey(agentId)) {
    params.set(CHAT_AGENT_PARAM, agentId);
  } else if (isRemoteAgentKey(params.get(CHAT_AGENT_PARAM))) {
    params.delete(CHAT_AGENT_PARAM);
  }
  const next = params.toString();
  return next ? `?${next}` : "";
}

export function buildChatPath(
  sessionId?: string | null,
  agentId?: string | null,
): string {
  const path = sessionId ? `${CHAT_BASE_PATH}/${sessionId}` : CHAT_BASE_PATH;
  return `${path}${chatAgentSearch("", agentId)}`;
}

/**
 * The agent whose service resolves a Chat link: the agent the link names,
 * else the selected agent — or, while a remote agent is selected, the last
 * local one, because a link that names no agent is a local link.
 */
export function chatRouteOwner(
  search: string,
  selectedAgent: string,
  lastLocalAgent: string,
): string {
  const named = new URLSearchParams(search).get(CHAT_AGENT_PARAM)?.trim();
  if (named) return named;
  return isRemoteAgentKey(selectedAgent) ? lastLocalAgent : selectedAgent;
}
