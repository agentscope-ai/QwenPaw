/** Stable diagnostics for consumers. The page localizes these at render time. */
export class ExecutionIssue extends Error {
  readonly reason: "status" | "busy" | "request" | "payload";
  readonly status?: number;

  static statusFailure(cause: unknown) {
    return Object.assign(new ExecutionIssue("status"), { cause });
  }

  constructor(reason: ExecutionIssue["reason"], status?: number) {
    super(
      reason === "status"
        ? "Execution status is not confirmed"
        : reason === "busy"
        ? "Conversation is not idle"
        : reason === "payload"
        ? "Cannot encode chat payload"
        : `Chat request failed (${status})`,
    );
    this.reason = reason;
    this.status = status;
  }
}
