import { draftKey, draftEpoch } from "../domain/inputDraft";
import { ApiError } from "../../../api/request";
import { createClientMessageId } from "../../../utils/clientMessageId";
import type {
  SteerContent,
  SteerReceipt,
} from "../../../pages/Chat/steerTimeline";
import {
  conversationActivity,
  type createActivityGate,
} from "../../conversation-host/activityGate";
import type { ConversationRef } from "../domain/history";
import {
  steerTransport,
  type SteerStatus,
  type SteerTransport,
} from "../transport/steer";
import type { SubmissionOutcome } from "./submissionReceipt";

export class SteerTargetChanged extends Error {}

interface PendingSteer {
  scope: string;
  receipt: SteerReceipt;
}
const receiptKey = (receipt: SteerReceipt) =>
  JSON.stringify([receipt.turn_id, receipt.client_message_id]);

function isServerReceipt(receipt: SteerReceipt) {
  return (
    Number.isSafeInteger(receipt.revision) &&
    receipt.revision > 0 &&
    ["accepted", "applied", "failed"].includes(receipt.status)
  );
}
export interface SteerSnapshot {
  queuedId?: string;
  receipts: readonly SteerReceipt[];
  status?: SteerStatus;
  pending?: PendingSteer;
  submitting: boolean;
  loading: boolean;
  error?: unknown;
  storageError?: unknown;
}

export function createConversationSteer(
  scope: ConversationRef,
  dependencies: {
    transport?: SteerTransport;
    gate?: ReturnType<typeof createActivityGate>;
    storage?: Pick<Storage, "getItem" | "setItem" | "removeItem">;
  } = {},
) {
  const target = Object.freeze({ ...scope });
  const transport = dependencies.transport ?? steerTransport;
  const gate = dependencies.gate ?? conversationActivity;
  const epoch = draftEpoch();
  const key = draftKey(target.agentId, target.chatId, "") + ":steer";
  let snapshot: SteerSnapshot = {
    receipts: [],
    submitting: false,
    loading: false,
  };
  let disposed = false;
  let version = 0;
  let reading: AbortController | undefined;
  let sending: AbortController | undefined;
  const listeners = new Set<() => void>();
  const publish = (patch: Partial<SteerSnapshot>) => {
    if (disposed) return;
    snapshot = { ...snapshot, ...patch };
    listeners.forEach((listener) => listener());
  };
  const storage = () => dependencies.storage ?? globalThis.sessionStorage;
  try {
    storage().removeItem(
      "qwenpaw-next-steer:" + JSON.stringify([target.agentId, target.chatId]),
    );
    const raw = storage().getItem(key);
    if (raw) {
      const saved = JSON.parse(raw) as PendingSteer;
      if (
        typeof saved.scope !== "string" ||
        !saved.receipt?.client_message_id ||
        !saved.receipt.turn_id ||
        !Array.isArray(saved.receipt.content)
      )
        throw new Error("Invalid pending steer receipt");
      const pending = {
        ...saved,
        receipt: { ...saved.receipt, status: "unknown" },
      };
      snapshot = { ...snapshot, pending, receipts: [pending.receipt] };
    }
  } catch (storageError) {
    snapshot = { ...snapshot, storageError };
  }
  const persist = (pending?: PendingSteer) => {
    if (disposed || epoch !== draftEpoch()) return;
    try {
      if (pending) storage().setItem(key, JSON.stringify(pending));
      else storage().removeItem(key);
    } catch (storageError) {
      return storageError;
    }
  };
  let pageKeys = new Set<string>();
  const merge = (
    incoming: readonly SteerReceipt[],
    retained = snapshot.receipts,
    status = snapshot.status,
  ) => {
    const values = new Map(
      retained.map((receipt) => [receiptKey(receipt), receipt]),
    );
    let queuedId = snapshot.queuedId;
    for (const receipt of incoming) {
      const id = receiptKey(receipt);
      if (
        receipt.status !== "failed" &&
        (receipt.disposition === "followup_queued" ||
          receipt.disposition === "started")
      ) {
        values.delete(id);
        queuedId = receipt.client_message_id;
        continue;
      }
      const previous = values.get(id);
      if (previous && previous.revision > receipt.revision) continue;
      values.set(id, {
        ...receipt,
        message: receipt.message ?? previous?.message,
        created_at: receipt.created_at ?? previous?.created_at,
      });
    }
    publish({ receipts: [...values.values()], status, queuedId });
  };
  const refresh = async (): Promise<SteerStatus | undefined> => {
    if (disposed || snapshot.submitting) return;
    reading?.abort();
    const controller = new AbortController();
    reading = controller;
    const visit = ++version;
    // Old pages can contain applied receipts without embedded messages.
    // They must not monopolize polling while the active run awaits input.
    const activeTurn = snapshot.status?.turn_id;
    const needsMessage = (receipt: SteerReceipt) =>
      receipt.status === "applied" && !receipt.message;
    const probe =
      snapshot.pending?.receipt ??
      snapshot.receipts.find(
        (r) => r.turn_id === activeTurn && r.status === "accepted",
      ) ??
      snapshot.receipts.find((r) => r.status === "accepted") ??
      snapshot.receipts.find(
        (r) => r.turn_id === activeTurn && needsMessage(r),
      ) ??
      snapshot.receipts.find(needsMessage);
    const pageProbe =
      probe &&
      snapshot.receipts.some(
        (r) => r.turn_id === probe.turn_id && pageKeys.has(receiptKey(r)),
      );
    publish({ loading: true, error: undefined });
    try {
      const response = await transport.status(
        target,
        controller.signal,
        probe?.turn_id,
      );
      if (disposed || controller.signal.aborted || visit !== version) return;
      if (probe && transport.receipt) {
        const receipt = await transport.receipt(
          target,
          probe,
          controller.signal,
        );
        if (disposed || controller.signal.aborted || visit !== version) return;
        if (receipt) response.receipts = [...response.receipts, receipt];
      }
      // A page query returns the whole turn. Enrich only entries still
      // tracked here, including local submissions made after that page loaded.
      const tracked = pageProbe && new Set(snapshot.receipts.map(receiptKey));
      const result = tracked
        ? {
            ...response,
            receipts: response.receipts.filter((receipt) =>
              tracked.has(receiptKey(receipt)),
            ),
          }
        : response;
      if (snapshot.pending && snapshot.pending.scope !== result.scope)
        throw new Error(
          "Steer scope changed; the pending input cannot be reconciled",
        );
      if (!result.receipts.every(isServerReceipt))
        throw new Error("Unconfirmed steer receipt state");
      merge(result.receipts, snapshot.receipts, result);
      const pending = snapshot.pending;
      if (
        pending &&
        pending.scope === result.scope &&
        result.receipts.some(
          (receipt) =>
            receipt.turn_id === pending.receipt.turn_id &&
            receipt.client_message_id === pending.receipt.client_message_id,
        )
      ) {
        publish({ pending: undefined, storageError: persist() });
      }
      return result;
    } catch (error) {
      if (!disposed && visit === version && !controller.signal.aborted)
        publish({ error });
    } finally {
      if (reading === controller) {
        reading = undefined;
        publish({ loading: false });
      }
    }
  };
  function clearPending(pending: PendingSteer) {
    publish({
      pending: undefined,
      storageError: persist(),
      receipts: snapshot.receipts.filter(
        (r) => receiptKey(r) !== receiptKey(pending.receipt),
      ),
    });
  }
  return {
    getSnapshot: () => snapshot,
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    refresh,
    confirmHistory(id: string) {
      const pending = snapshot.pending;
      if (
        disposed ||
        !pending ||
        snapshot.submitting ||
        pending.receipt.client_message_id !== id
      )
        return;
      clearPending(pending);
    },
    releasePending(id: string, restore?: (text: string) => boolean) {
      const pending = snapshot.pending;
      if (
        disposed ||
        epoch !== draftEpoch() ||
        snapshot.submitting ||
        snapshot.loading ||
        !pending ||
        pending.receipt.client_message_id !== id ||
        snapshot.status?.turn_id !== null ||
        snapshot.error
      )
        return false;
      const text = pending.receipt.content
        .flatMap((part) =>
          part.type === "text" && typeof part.text === "string"
            ? [part.text]
            : [],
        )
        .join("\n");
      if (restore && (!text || !restore(text))) return false;
      clearPending(pending);
      return true;
    },
    hydrate(receipts: readonly SteerReceipt[]) {
      if (disposed) return;
      // A page echo of an in-flight or accepted local input does not
      // transfer ownership until history has a terminal revision.
      const live = new Set(
        snapshot.receipts
          .filter(
            (r) => r.status === "accepted" && !pageKeys.has(receiptKey(r)),
          )
          .map(receiptKey),
      );
      const pending = snapshot.pending && receiptKey(snapshot.pending.receipt);
      if (pending) live.add(pending);
      const next = new Set(
        receipts
          .filter((r) => r.status !== "accepted" || !live.has(receiptKey(r)))
          .map(receiptKey),
      );
      const keep = (receipt: SteerReceipt) => {
        const key = receiptKey(receipt);
        return key === pending || !pageKeys.has(key) || next.has(key);
      };
      const retained = snapshot.receipts.filter(keep);
      const status = snapshot.status && {
        ...snapshot.status,
        receipts: snapshot.status.receipts.filter(keep),
      };
      pageKeys = next;
      merge(receipts, retained, status);
    },
    async submit(
      content: SteerContent,
      expected = snapshot.status,
      admission?: { intent: "auto" | "steer"; approvalLevel?: string },
    ): Promise<{ outcome: SubmissionOutcome }> {
      if (
        disposed ||
        snapshot.submitting ||
        snapshot.pending ||
        !content.length
      )
        return { outcome: "rejected" };
      if (
        gate.getOperations(target).some((operation) => operation !== "upload")
      )
        return { outcome: "rejected" };
      // The status turn is the current control, even for a historical receipt query.
      const expectedTurn = expected?.turn_id;
      const expectedScope = expected?.scope;
      const input = structuredClone(content);
      const lease = gate.begin(target, "steer");
      if (!lease || disposed) {
        lease?.release();
        return { outcome: "rejected" };
      }
      const controller = new AbortController();
      sending = controller;
      reading?.abort();
      ++version;
      publish({ submitting: true, loading: false, error: undefined });
      let pending: PendingSteer | undefined;
      try {
        if (disposed) return { outcome: "rejected" };
        const status = await transport.status(target, controller.signal);
        if (disposed || controller.signal.aborted)
          return { outcome: "rejected" };
        if (!status.receipts.every(isServerReceipt))
          throw new Error("Unconfirmed steer receipt state");
        const knownTarget =
          typeof expectedTurn === "string" &&
          expectedTurn.trim() &&
          typeof expectedScope === "string" &&
          expectedScope.trim();
        if (knownTarget && status.scope !== expectedScope)
          throw new SteerTargetChanged();
        merge(status.receipts, snapshot.receipts, status);
        if (knownTarget && status.turn_id !== expectedTurn)
          throw new SteerTargetChanged();
        if (
          status.can_steer !== true ||
          typeof status.scope !== "string" ||
          !status.scope.trim() ||
          typeof status.turn_id !== "string" ||
          !status.turn_id.trim()
        )
          throw new Error(status.reason || "Steering is unavailable");
        pending = {
          scope: status.scope,
          receipt: {
            turn_id: status.turn_id,
            client_message_id: createClientMessageId(),
            user_message_id: "",
            content: input,
            append_seq: Number.MAX_SAFE_INTEGER,
            revision: 0,
            status: "submitting",
            created_at: Date.now() / 1000,
          },
        };
        publish({ pending });
        merge([pending.receipt]);
        if (disposed) return { outcome: "rejected" };
        // No subscriber notification between writing the marker and dispatch.
        const storageError = persist(pending);
        const submission = transport.submit(
          target,
          {
            ...admission,
            turn_id: pending.receipt.turn_id,
            client_message_id: pending.receipt.client_message_id,
            content: input,
          },
          controller.signal,
        );
        publish({ storageError });
        const receipt = await submission;
        if (
          receipt.client_message_id !== pending.receipt.client_message_id ||
          receipt.turn_id !== pending.receipt.turn_id
        )
          throw new Error("Steer receipt identity mismatch");
        if (!isServerReceipt(receipt))
          throw new Error("Unconfirmed steer receipt state");
        if (disposed) return { outcome: "unknown" };
        merge([receipt]);
        publish({ pending: undefined, storageError: persist() });
        return {
          outcome: receipt.status === "failed" ? "rejected" : "accepted",
        };
      } catch (error) {
        const rejected =
          !pending ||
          (error instanceof ApiError &&
            error.status >= 400 &&
            error.status < 500 &&
            error.status !== 408);
        if (pending && !disposed) {
          const updated = {
            ...pending,
            receipt: {
              ...pending.receipt,
              status: rejected ? "failed" : "unknown",
              reason: String(error),
            },
          };
          const storageError = persist(rejected ? undefined : updated);
          merge([updated.receipt]);
          publish({ pending: rejected ? undefined : updated, storageError });
        }
        publish({ error });
        return { outcome: rejected ? "rejected" : "unknown" };
      } finally {
        lease.release();
        if (sending === controller) sending = undefined;
        publish({ submitting: false });
      }
    },
    dispose() {
      disposed = true;
      ++version;
      reading?.abort();
      sending?.abort();
      listeners.clear();
    },
  };
}
