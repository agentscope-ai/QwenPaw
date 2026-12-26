import type { SubmissionPreparation } from "./execution";
import type { createConversationRuntime } from "./conversation";

export type SubmissionOutcome = "accepted" | "rejected" | "unknown";

/** Resolve the input transaction at receipt time while execution keeps streaming. */
export function submitForComposer(
  runtime: ReturnType<typeof createConversationRuntime>,
  payload: Record<string, unknown>,
  prepare?: SubmissionPreparation,
): Promise<{ outcome: SubmissionOutcome }> {
  const previous = runtime.read.getSnapshot().execution.submission?.requestId;
  return new Promise((resolve) => {
    let settled = false;
    let unsubscribe = () => {};
    const finish = (outcome: SubmissionOutcome) => {
      if (settled) return;
      settled = true;
      unsubscribe();
      resolve({ outcome });
    };
    const observe = (finished = false) => {
      const submission = runtime.read.getSnapshot().execution.submission;
      if (!submission || submission.requestId === previous) {
        if (finished) finish("rejected");
        return;
      }
      if (["accepted", "rejected", "unknown"].includes(submission.outcome))
        finish(submission.outcome as SubmissionOutcome);
      else if (finished)
        finish(submission.outcome === "preparing" ? "rejected" : "unknown");
    };
    unsubscribe = runtime.read.subscribe(() => observe());
    void runtime.submit(payload, prepare).then(
      () => observe(true),
      () => observe(true),
    );
  });
}
