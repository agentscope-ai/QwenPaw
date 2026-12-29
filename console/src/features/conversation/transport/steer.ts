import { chatApi, type InputReceipt } from "../../../api/modules/chat";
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
  intent?: "auto" | "steer";
  approvalLevel?: string;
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
  receipt?(
    scope: ConversationRef,
    input: SteerReceipt,
    signal: AbortSignal,
  ): Promise<SteerReceipt | undefined>;
}

function toSteerReceipt(
  input: SteerSubmission,
  receipt: InputReceipt,
): SteerReceipt {
  const failed =
    receipt.disposition === "rejected" ||
    ["failed", "cancelled", "unconsumed"].includes(receipt.status) ||
    (receipt.disposition === "steer_accepted" &&
      receipt.run_id != null &&
      receipt.run_id !== input.turn_id);
  const applied = ["applied", "completed"].includes(receipt.status);
  return {
    ...input,
    disposition: receipt.disposition,
    user_message_id: "",
    append_seq: receipt.sequence ?? Number.MAX_SAFE_INTEGER,
    revision: failed || applied ? 2 : 1,
    status: failed ? "failed" : applied ? "applied" : "accepted",
    reason: receipt.reason,
  };
}

export const steerTransport: SteerTransport = {
  async status(scope, signal) {
    const status = await chatApi.getChatStatus(scope.chatId, {
      agentId: scope.agentId,
      signal,
    });
    const runId = status.status === "running" ? status.run_id ?? null : null;
    return {
      scope: JSON.stringify([scope.agentId, scope.chatId]),
      turn_id: runId,
      can_steer: Boolean(runId),
      needs_sync: false,
      receipts: [],
    };
  },
  async submit(scope, input, signal) {
    const receipt = await chatApi.submitChatInput(
      scope.chatId,
      input.client_message_id,
      input.content,
      scope.agentId,
      {
        intent: input.intent ?? "steer",
        approvalLevel: input.approvalLevel,
        duringRunId: input.turn_id,
        signal,
      },
    );
    return toSteerReceipt(input, receipt);
  },
  async receipt(scope, input, signal) {
    const [receipt] = await chatApi.getInputReceipts(
      scope.chatId,
      [input.client_message_id],
      scope.agentId,
      signal,
    );
    return receipt ? toSteerReceipt(input, receipt) : undefined;
  },
};
