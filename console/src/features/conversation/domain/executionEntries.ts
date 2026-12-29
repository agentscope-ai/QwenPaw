import { executionGroupKey, type ExecutionRecord } from "./executionRecord";
import { getTranscriptTurnId } from "./historyFragments";
import type { ExecutionTiming } from "./timing";

export interface ExecutionEntry<R extends ExecutionRecord = ExecutionRecord> {
  key: string;
  records: readonly R[];
  tool?: {
    call?: R;
    result?: R;
    callData?: Record<string, unknown>;
    resultData?: Record<string, unknown>;
  };
}

export function toolParameters(raw: unknown): Record<string, unknown> {
  if (typeof raw === "string") {
    try {
      raw = JSON.parse(raw);
    } catch {
      return {};
    }
  }
  return raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
}

export function toolDisplayTitle(name: string | undefined, args: unknown) {
  if (name !== "execute_shell_command") return;
  const { title } = toolParameters(args);
  return typeof title === "string" ? title.trim() || undefined : undefined;
}

export function isToolMessage(
  record: ExecutionRecord,
): record is ExecutionRecord & { message: { type: string } } {
  const type = record.message.type;
  return (
    typeof type === "string" &&
    /^(plugin_call|function_call|mcp_tool_call)(_output)?$/.test(type)
  );
}

export function toolData(record: ExecutionRecord) {
  const content = record.message.content;
  if (!Array.isArray(content) || content.length !== 1) return;
  const block = content[0];
  if (!block || typeof block !== "object") return;
  const data = (block as Record<string, unknown>).data;
  if (!data || typeof data !== "object" || Array.isArray(data)) return;
  return data as Record<string, unknown>;
}

/** Presentation grouping only; never merge or rewrite canonical messages. */
export function projectExecutionEntries<R extends ExecutionRecord>(
  records: readonly R[],
): ExecutionEntry<R>[] {
  const boundaries = new Map<string, string>();
  const candidates = new Map<string, { call: R[]; result: R[] }>();
  const identities = new Map<R, string>();
  for (const record of records) {
    const scope = executionGroupKey(record);
    const turnId = getTranscriptTurnId(record.message);
    if (turnId) boundaries.set(scope, `turn:${turnId}`);
    else if (
      record.message.role === "user" &&
      (record.message.metadata as Record<string, unknown> | undefined)
        ?.input_kind !== "steer"
    )
      boundaries.set(scope, `user:${record.key}`);
    if (!isToolMessage(record)) continue;
    const type = record.message.type;
    const data = toolData(record);
    if (typeof data?.call_id !== "string" || !data.call_id.trim()) continue;
    const identity = JSON.stringify([
      scope,
      boundaries.get(scope) ?? "unanchored",
      type.replace(/_output$/, ""),
      data.call_id,
    ]);
    identities.set(record, identity);
    const bucket = candidates.get(identity) ?? { call: [], result: [] };
    bucket[type.endsWith("_output") ? "result" : "call"].push(record);
    candidates.set(identity, bucket);
  }
  const consumed = new Set<R>();
  const entries: ExecutionEntry<R>[] = [];
  for (const record of records) {
    if (consumed.has(record)) continue;
    const identity = identities.get(record);
    const bucket = identity ? candidates.get(identity) : undefined;
    if (!bucket || bucket.call.length > 1 || bucket.result.length > 1) {
      entries.push({ key: record.key, records: [record] });
      continue;
    }
    const call = bucket.call[0];
    const result = bucket.result[0];
    const callData = call && toolData(call);
    const resultData = result && toolData(result);
    // A reused ID with conflicting names cannot establish one tool step.
    if (
      callData?.name != null &&
      resultData?.name != null &&
      callData.name !== resultData.name
    ) {
      entries.push({ key: record.key, records: [record] });
      continue;
    }
    const members = [call, result].filter((item): item is R => !!item);
    members.forEach((item) => consumed.add(item));
    entries.push({
      key: (call ?? result).key,
      records: members,
      tool: {
        call,
        result,
        callData,
        resultData,
      },
    });
  }
  return entries;
}

/** Never pass another tool's output to a renderer selected by the call. */
export function toolRendererName(tool: NonNullable<ExecutionEntry["tool"]>) {
  const name = tool.callData?.name;
  const resultName = tool.resultData?.name;
  if (typeof name !== "string" || !name.trim()) return;
  if (resultName != null && resultName !== name) return;
  return name;
}

/** Harness timing belongs to a single output, even without a matching call. */
export function toolResultTiming(
  result?: ExecutionRecord,
): ExecutionTiming | undefined {
  if (
    !result ||
    !isToolMessage(result) ||
    !result.message.type.endsWith("_output")
  )
    return;
  const data = toolData(result);
  const durationMs = data?.duration_ms;
  if (
    typeof data?.provider_type === "string" &&
    typeof durationMs === "number" &&
    Number.isSafeInteger(durationMs) &&
    durationMs >= 0 &&
    ["completed", "failed", "cancelled", "canceled"].includes(
      String(result.message.status),
    )
  )
    return { source: "server", durationMs };
}

export function toolOffloadInstance(
  result?: ExecutionRecord,
): string | undefined {
  if (
    !result ||
    "runId" in result.scope ||
    result.message.role !== "tool" ||
    result.message.type !== "plugin_call_output"
  )
    return;
  const instance = (
    result.message.metadata as Record<string, unknown> | undefined
  )?.qwenpaw_offload_instance_id;
  return typeof instance === "string" && instance ? instance : undefined;
}

/** Decode the native tool's serialized text blocks without stringifying objects. */
export function resultText(output: unknown): string {
  let value = output;
  if (typeof output === "string" && output.trimStart().startsWith("[")) {
    try {
      value = JSON.parse(output);
    } catch {
      return output;
    }
  }
  if (Array.isArray(value))
    return value
      .filter(
        (block) => block?.type === "text" && typeof block.text === "string",
      )
      .map((block) => block.text)
      .join("\n");
  return typeof value === "string" ? value : "";
}

function isShellTool(name: unknown) {
  return (
    typeof name === "string" &&
    [
      "execute_shell_command",
      "run_shell_command",
      "shell",
      "bash",
      "terminal",
      "run_command",
    ].includes(name)
  );
}

/** Native history may retain the default "running" state on delivered results. */
function nativeOutcome(data: Record<string, unknown>, name: unknown) {
  if (isShellTool(name)) {
    if (data.state === "success" || data.is_error === false) return "completed";
    const text = resultText(data.output);
    if (
      /^Command failed with exit code -?[1-9]\d*\.(?:\r?\n\[(?:stdout|stderr)\]|$)/.test(
        text,
      )
    )
      return "failed";
    return;
  }
  if (data.state !== "running") return;
  switch (name) {
    case "run_tool_batch":
    case "browser_use": {
      const { ok } = toolParameters(resultText(data.output));
      if (typeof ok === "boolean") return ok ? "completed" : "failed";
      return;
    }
    case "write_file":
    case "append_file":
      if (/^(?:Wrote|Appended) \d+ bytes to /.test(resultText(data.output)))
        return "completed";
      return;
    case "get_current_time":
      if (/^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d/.test(resultText(data.output)))
        return "completed";
      return;
    case "read_file": {
      const text = resultText(data.output);
      if (
        /^Error: The (?:file|path) .+ (?:does not exist|is not a file)\.$/.test(
          text,
        )
      )
        return "failed";
      if (text && !text.startsWith("Error:")) return "completed";
    }
  }
}

export function toolExecutionStatus(
  tool: NonNullable<ExecutionEntry["tool"]>,
): "running" | "completed" | "failed" | "interrupted" | "unknown" {
  const state = tool.resultData?.state;
  if (state === "interrupted" || state === "cancelled" || state === "canceled")
    return "interrupted";
  if (state === "error" || state === "denied" || state === "failed")
    return "failed";
  // Harness streams complete the envelope even for a failed tool.
  const data = tool.resultData;
  if (data?.is_error === true) return "failed";
  if (typeof data?.provider_type === "string") {
    const outcome = data.status;
    if (outcome === "failed" || outcome === "declined") return "failed";
    if (
      outcome === "interrupted" ||
      outcome === "cancelled" ||
      outcome === "canceled"
    )
      return "interrupted";
  }
  // A failed call may never produce output. Once paired, the result
  // owns the outcome, even if it arrived after the call was canceled.
  const status = (tool.result ?? tool.call)?.message.status;
  if (status === "failed" || status === "rejected") return "failed";
  if (status === "cancelled" || status === "canceled") return "interrupted";
  // Delivering arguments or a partial result does not prove success.
  if (!tool.result) return "unknown";
  const metadata = tool.result.message.metadata as
    | { metadata?: { third_party_backend?: unknown } }
    | undefined;
  const thirdParty =
    typeof metadata?.metadata?.third_party_backend === "string";
  if (
    status === "completed" &&
    data &&
    !("runId" in tool.result.scope) &&
    !toolOffloadInstance(tool.result)
  ) {
    const name = data.name ?? tool.callData?.name;
    const code = data.exit_code ?? data.exitCode;
    if (
      Number.isSafeInteger(code) &&
      (data.provider_type === "commandExecution" || isShellTool(name))
    )
      return code === 0 ? "completed" : "failed";
    if (!thirdParty && !data.provider_type) {
      const outcome = nativeOutcome(data, name);
      if (outcome) return outcome;
    }
  }
  if (status === "completed" && state !== "running") {
    // Third-party history keeps the delivery status but can discard the
    // provider outcome on both session append and history hydration.
    if (
      thirdParty &&
      state !== "success" &&
      data?.is_error !== false &&
      data?.status !== "completed"
    )
      return "unknown";
    return "completed";
  }
  if (status === "in_progress" || status === "created") return "running";
  return "unknown";
}
