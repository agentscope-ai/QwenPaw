import { request } from "../../../api/request";
import type {
  SteerContent,
  SteerReceipt,
} from "../../../pages/Chat/steerTimeline";
import type { ConversationRef } from "../domain/history";

export interface SteerStatus {
  scope: string;
  turn_id: string | null;
  can_steer: boolean;
  needs_sync: boolean;
  reason?: string;
  receipts: SteerReceipt[];
}
export interface SteerSubmission {
  turn_id: string;
  client_message_id: string;
  content: SteerContent;
}
export interface SteerTransport {
  status(
    scope: ConversationRef,
    signal: AbortSignal,
    turnId?: string,
  ): Promise<SteerStatus>;
  submit(
    scope: ConversationRef,
    input: SteerSubmission,
    signal: AbortSignal,
  ): Promise<SteerReceipt>;
}
/** Main-chat execution API: the existing status endpoint can reconcile abandoned receipts. */
export const steerTransport: SteerTransport = {
  status: (scope, signal, turnId) =>
    request(
      `/chats/${encodeURIComponent(scope.chatId)}/steer${
        turnId ? `?${new URLSearchParams({ turn_id: turnId })}` : ""
      }`,
      { headers: { "X-Agent-Id": scope.agentId }, signal, timeout: 10000 },
    ),
  submit: (scope, input, signal) =>
    request(`/chats/${encodeURIComponent(scope.chatId)}/steer`, {
      method: "POST",
      headers: { "X-Agent-Id": scope.agentId },
      signal,
      timeout: 10000,
      body: JSON.stringify(input),
    }),
};
