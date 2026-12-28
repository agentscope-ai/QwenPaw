import { parseErrorDetail } from "@/utils/error";

export function readConnection(json: string): Record<string, unknown> | null {
  try {
    const value = JSON.parse(json);
    return value && typeof value === "object" && !Array.isArray(value)
      ? value
      : null;
  } catch {
    return null;
  }
}

export function connectionError(
  config: Record<string, unknown> | null,
): string | null {
  if (!config) return "skills.configInvalidJson";
  if (typeof config.name !== "string" || !config.name.trim())
    return "mcp.form.nameRequired";
  const local = config.transport === "stdio";
  const endpoint = local ? config.command : config.url;
  if (typeof endpoint !== "string" || !endpoint.trim())
    return local ? "mcp.form.commandRequired" : "mcp.form.urlRequired";
  return null;
}

// MCPClientUpdateRequest accepts JSON booleans, 0/1 and these strings.
// Missing/null is a partial update. Reject invalid input without coercing it.
export function enabledEdit(value: unknown, saved: boolean | undefined) {
  if (value == null) return undefined;
  const raw = typeof value === "string" ? value.toLowerCase() : value;
  let enabled: boolean;
  if (
    raw === true ||
    raw === 1 ||
    (typeof raw === "string" &&
      ["1", "true", "on", "yes", "y", "t"].includes(raw))
  )
    enabled = true;
  else if (
    raw === false ||
    raw === 0 ||
    (typeof raw === "string" &&
      ["0", "false", "off", "no", "n", "f"].includes(raw))
  )
    enabled = false;
  else return null;
  return enabled === saved ? undefined : enabled;
}

// Local to one editing session. A valid omission (including null) breaks
// continuity with the sent field without resolving the server-side intent.
export type EnabledDraft = {
  current: boolean | undefined;
  lastSent?: boolean;
  rejected?: { target: boolean; withdraw?: () => void };
  detached?: boolean;
  invalidated?: boolean;
};

export function observeEnabled(draft: EnabledDraft, value: unknown) {
  const next = enabledEdit(value, undefined);
  if (next !== null && next !== draft.lastSent) {
    draft.lastSent = undefined;
    draft.rejected?.withdraw?.();
    draft.rejected = undefined;
  }
}

// Retain only top-level keys. A nested validation path identifies the
// whole JSON property replaced by PUT, never a separately writable leaf.
export function rejectedFields(error: unknown) {
  const detail: unknown =
    parseErrorDetail(error) ??
    (error instanceof Error ? error.message : undefined);
  const keys = new Set<string>();
  if (Array.isArray(detail)) {
    for (const issue of detail) {
      const loc = issue?.loc;
      if (Array.isArray(loc) && loc[0] === "body" && typeof loc[1] === "string")
        keys.add(loc[1]);
    }
  } else if (
    typeof detail === "string" &&
    (/^MCP client name '.+' (?:conflicts with existing MCP client key|already exists for MCP client)/i.test(
      detail,
    ) ||
      /^(?:name already exists|duplicate name)$/i.test(detail))
  ) {
    // The uniqueness check returns text rather than a validation path.
    keys.add("name");
  }
  return keys;
}

// Each editor owns its field history. A successful independent edit must
// not erase an earlier rejection or turn a missing receipt into success.
type Fields = Record<string, unknown>;
export type SettleEdit = (
  outcome: object | "rejected" | "unknown",
  invalid?: ReadonlySet<string>,
  validationTarget?: boolean,
) => void;
type Attempt = {
  revision: number;
  value: unknown;
  state: "pending" | "rejected" | "unknown";
  issue?: "field" | "group";
  matchesTarget?: (current: Fields) => boolean;
};
type Field = { known: unknown; attempt?: Attempt };

// The driver stores just one endpoint. HTTP and SSE share the same fields.
// Keep the inactive values in the editor, never in the outgoing patch.
const stdio = { command: "", args: [], cwd: "", env: {} };
const remote = { url: "", headers: {}, http_timeout: null };
const independentKeys = ["name", "description", "tools"];
const endpointKeys = [
  "transport",
  ...Object.keys(stdio),
  ...Object.keys(remote),
];
function inactive(transport: unknown): Fields {
  if (transport === "stdio") return remote;
  if (transport === "streamable_http" || transport === "sse") return stdio;
  return {};
}

export function connectionDraft(initial: Fields) {
  const fields = new Map<string, Field>();
  for (const [key, known] of Object.entries(initial))
    fields.set(key, { known });
  return {
    fields,
    initial,
    enabled: initial.enabled,
    revision: -1,
    edits: new Map<string, number>(),
    rejectedSwitch: undefined as
      | { target: boolean; blockers: Map<string, unknown> }
      | undefined,
  };
}

type Draft = ReturnType<typeof connectionDraft>;
const same = (a: unknown, b: unknown) =>
  JSON.stringify(a) === JSON.stringify(b);

// Compare editable values separately from the server's write projection.
function canonical(key: string, value: unknown) {
  if (key === "name" && typeof value === "string") return value.trim();
  if (key !== "http_timeout") return value;
  // The positive float field accepts true and decimal separators. Keep
  // the original payload; never coerce missing/invalid input to zero.
  if (value === true) return 1;
  if (typeof value !== "string") return value;
  const parts = value.trim().split("_");
  if (!parts.every((part) => /^[+eE.0-9-]+$/.test(part))) return value;
  const seconds = Number(parts.join(""));
  return Number.isFinite(seconds) && seconds > 0 ? seconds : value;
}

function equivalent(key: string, a: unknown, b: unknown) {
  return same(canonical(key, a), canonical(key, b));
}

// Mirror mask_secret_value for a successful PUT only. A GET showing the
// same mask cannot establish whether a previously interrupted write landed.
function projectedBinding(key: string, name: string, value: string) {
  const publicKeys =
    key === "headers"
      ? ["accept", "content-type", "user-agent", "x-client-name"]
      : ["node_env", "log_level", "debug", "mcp_mode"];
  if (publicKeys.includes(name.trim().toLowerCase())) return value;
  const chars = Array.from(value);
  const n = chars.length;
  if (n <= 8) return "*".repeat(n);
  const start = n <= 12 ? 1 : chars[2] === "-" ? 3 : 2;
  const end = n <= 12 ? 1 : n < 16 ? 2 : 4;
  return (
    chars.slice(0, start).join("") +
    "*".repeat(n - start - end) +
    chars.slice(-end).join("")
  );
}

function acknowledged(key: string, sent: unknown, received: unknown) {
  if (equivalent(key, sent, received)) return true;
  if (
    (key !== "headers" && key !== "env") ||
    !sent ||
    typeof sent !== "object" ||
    Array.isArray(sent) ||
    !received ||
    typeof received !== "object" ||
    Array.isArray(received)
  )
    return false;
  const entries = Object.entries(sent);
  return (
    entries.length === Object.keys(received).length &&
    entries.every(([name, value]) => {
      const actual = (received as Fields)[name];
      return (
        typeof value === "string" &&
        (actual === value || actual === projectedBinding(key, name, value))
      );
    })
  );
}

// A displayed mask can only refer to a binding on the original endpoint.
// When returning to a discarded endpoint the server has no such binding.
export function needsBindingInput(draft: Draft, latest: Fields) {
  const key = latest.transport === "stdio" ? "env" : "headers";
  const original = draft.initial[key] as Fields | undefined;
  const bindings = latest[key];
  if (!original || !bindings || typeof bindings !== "object") return false;
  const previous = draft.fields.get("transport")?.known;
  if (
    previous !== undefined &&
    (previous === "stdio") === (latest.transport === "stdio")
  )
    return false;
  return Object.entries(bindings).some(
    ([name, value]) =>
      typeof value === "string" &&
      value === original[name] &&
      /^(?:\*+|.{1,3}\*{4,}.{1,4})$/.test(value),
  );
}

// The target owns its arguments or network options. Within Stdio the
// working directory can be edited independently of a failed command.
function endpoint(transport: unknown) {
  return transport === "stdio"
    ? { target: ["transport", "command"], options: ["args", "env"] }
    : { target: ["transport", "url"], options: ["headers", "http_timeout"] };
}

// A missing receipt permits two destinations, the one before dispatch
// and the one requested. Never attach a draft to a third destination.
function targetCheck(draft: Draft, fields: Fields) {
  const before = draft.fields.get("transport")?.known;
  const after = fields.transport ?? before;
  const original = endpoint(before).target.map(
    (key) => draft.fields.get(key)?.known,
  );
  const requested = endpoint(after).target.map(
    (key) => fields[key] ?? draft.fields.get(key)?.known,
  );
  return (current: Fields) => {
    const actual = endpoint(current.transport).target.map(
      (key) => current[key],
    );
    return same(actual, original) || same(actual, requested);
  };
}

// Locate a deletion in the last *valid* JSON. Only a range wholly inside
// one value identifies an edit. A key, separator or whole-document edit
// cannot authorize a retry. Nested values belong to their top-level field.
export function interruptedField(source: string, next: string) {
  let start = 0;
  while (start < source.length && source[start] === next[start]) start++;
  let end = source.length;
  const offset = next.length - source.length;
  while (
    end > start &&
    end + offset > start &&
    source[end - 1] === next[end + offset - 1]
  )
    end--;
  if (!source.slice(start, end).trim()) return;

  let depth = 0;
  let key: string | undefined;
  let valueStart = 0;
  for (const { 0: token, index } of source.matchAll(
    /"(?:\\.|[^"\\])*"|[{}[\],:]/g,
  )) {
    if (depth === 1) {
      if (token === "," || token === "}") {
        if (start >= valueStart && end <= index) return key;
        key = undefined;
      } else if (token === ":") valueStart = index + 1;
      else if (!key && token.startsWith('"')) key = JSON.parse(token);
    }
    if (token === "{" || token === "[") depth++;
    if (token === "}" || token === "]") depth--;
  }
}

// Keep edit order, not draft values. Re-entering a failed destination or
// option during one debounce is distinct from editing unrelated metadata.
export function observeEdits(
  draft: Draft,
  previous: Fields,
  next: Fields,
  revision: number,
  resumed?: string,
) {
  const hidden = inactive(next.transport);
  const changed = [...independentKeys, ...endpointKeys].filter(
    (key) =>
      !(key in hidden) &&
      (key === resumed || !equivalent(key, previous[key], next[key])),
  );
  if (
    !changed.length &&
    enabledEdit(previous.enabled, undefined) ===
      enabledEdit(next.enabled, undefined)
  )
    return;
  // A value restored to an in-flight request belongs to that request
  // once editing moves on. Re-entry after a failure remains explicit
  // even if the user subsequently edits another independent field.
  for (const key of independentKeys) {
    const attempt = draft.fields.get(key)?.attempt;
    if (
      attempt?.state === "pending" &&
      equivalent(key, next[key], attempt.value)
    )
      draft.edits.delete(key);
  }
  for (const key of changed) draft.edits.set(key, revision);
}

function editedFields(draft: Draft, latest: Fields, revision?: number) {
  const hidden = inactive(latest.transport);
  // Correcting a rejected group also saves its outstanding siblings.
  // Without a field path only an edit within that group can retry it.
  const correcting = new Set<number>();
  for (const [key, { attempt }] of draft.fields) {
    if (
      attempt?.state === "rejected" &&
      !equivalent(key, latest[key], attempt.value)
    )
      correcting.add(attempt.revision);
  }
  const fields = Object.fromEntries(
    Object.entries(latest).filter(([key, value]) => {
      if (
        ["enabled", "key", "connection_status", "connection_error"].includes(
          key,
        )
      )
        return false;
      if (Object.prototype.hasOwnProperty.call(hidden, key)) return false;
      const field = draft.fields.get(key);
      const attempt = field?.attempt;
      if (equivalent(key, value, field?.known)) return false;
      if (!attempt || !equivalent(key, value, attempt.value)) return true;
      return (
        attempt.revision === revision ||
        (draft.edits.get(key) ?? -1) > attempt.revision ||
        (attempt.state === "rejected" &&
          attempt.issue !== "field" &&
          correcting.has(attempt.revision))
      );
    }),
  );
  const { target, options } = endpoint(latest.transport);
  const attached = options.some((key) => key in fields);
  for (const key of target) {
    const field = draft.fields.get(key);
    const attempt = field?.attempt;
    if (
      !attempt ||
      !equivalent(key, latest[key], attempt.value) ||
      equivalent(key, latest[key], field.known)
    )
      continue;
    const reselected = target.some(
      (item) => (draft.edits.get(item) ?? -1) > attempt.revision,
    );
    if (attempt.state === "unknown" && (attached || reselected))
      fields[key] = latest[key];
    if (attempt.state === "rejected" && !(key in fields)) {
      // A rejected destination must be corrected before saving its options.
      if (reselected && attempt.issue !== "field") fields[key] = latest[key];
      else {
        for (const item of [...target, ...options]) delete fields[item];
        break;
      }
    }
  }
  // Keep valid siblings when correcting a rejected endpoint. An outstanding
  // validation error must not leave a partial change of endpoint behind.
  if (
    latest.transport !== draft.fields.get("transport")?.known &&
    endpointKeys.some((key) => key in fields)
  ) {
    for (const key of endpointKeys) {
      if (key in hidden) continue;
      const attempt = draft.fields.get(key)?.attempt;
      if (
        attempt?.state !== "rejected" ||
        !same(attempt.value, latest[key]) ||
        same(latest[key], draft.fields.get(key)?.known)
      )
        continue;
      if (attempt.issue === "field" && attempt.revision !== revision) {
        for (const field of endpointKeys) delete fields[field];
        break;
      }
      fields[key] = latest[key];
    }
  }
  return fields;
}

// A lost write may have changed the whole endpoint. Rebase only an actual
// endpoint edit (or explicit retry), never a rename or a switch on its own.
function reconcileEdit(draft: Draft, latest: Fields, fields: Fields) {
  const changed = endpointKeys.filter((key) => key in fields);
  const reentered = independentKeys.filter((key) => {
    const attempt = draft.fields.get(key)?.attempt;
    return (
      key in fields &&
      attempt?.state === "unknown" &&
      (draft.edits.get(key) ?? -1) > attempt.revision &&
      equivalent(key, attempt.value, latest[key])
    );
  });
  const switching =
    changed.length > 0 &&
    latest.transport !== draft.fields.get("transport")?.known;
  const { target, options } = endpoint(latest.transport);
  const selected = target.some((key) => key in fields);
  const affected = selected ? [...changed, ...options] : changed;
  const interrupted = new Map<number, Attempt>();
  for (const key of switching ? endpointKeys : affected) {
    const attempt = draft.fields.get(key)?.attempt;
    if (attempt?.state === "unknown")
      interrupted.set(attempt.revision, attempt);
  }
  if (!interrupted.size && !reentered.length) return;
  return (value: object) => {
    const current = value as Fields;
    for (const key of reentered) {
      const actual = current[key];
      if (
        key === "tools"
          ? actual !== null && !Array.isArray(actual)
          : typeof actual !== "string"
      )
        return null;
      if (equivalent(key, latest[key], actual)) {
        draft.fields.set(key, { known: actual });
        delete fields[key];
      }
    }
    if (!interrupted.size) return fields;
    const { transport } = current;
    if (
      transport !== "stdio" &&
      transport !== "sse" &&
      transport !== "streamable_http"
    )
      return null;
    for (const attempt of interrupted.values()) {
      if (attempt.matchesTarget && !attempt.matchesTarget(current)) return null;
    }
    const active = transport === "stdio" ? stdio : remote;
    if (
      !Object.entries(active).every(([key, fallback]) => {
        const item = current[key];
        if (fallback === null)
          return item === null || (typeof item === "number" && item > 0);
        if (Array.isArray(fallback)) return Array.isArray(item);
        if (typeof fallback === "string") return typeof item === "string";
        return (
          item !== null && typeof item === "object" && !Array.isArray(item)
        );
      })
    )
      return null;
    const actual: Fields = { ...current, ...inactive(transport) };
    const hidden = inactive(latest.transport);
    for (const key of endpointKeys) {
      // Do not overwrite a server-side change to an untouched setting.
      const previous = draft.fields.get(key);
      if (
        !switching &&
        !changed.includes(key) &&
        !(previous?.attempt && interrupted.has(previous.attempt.revision))
      )
        continue;
      if (
        key !== "transport" &&
        !previous?.attempt &&
        same(latest[key], previous?.known) &&
        (transport === "stdio") === (latest.transport === "stdio")
      )
        continue;
      draft.fields.set(key, { known: actual[key] });
      delete fields[key];
      if (key in hidden || latest[key] == null) continue;
      if (!equivalent(key, latest[key], actual[key])) fields[key] = latest[key];
    }
    return needsBindingInput(draft, latest) ? null : fields;
  };
}

// Only a known validation failure of other fields can carry an explicit
// switch through their correction. A lost receipt never enters this path.
function correctedSwitch(draft: Draft, latest: Fields) {
  const rejected = draft.rejectedSwitch;
  if (!rejected || enabledEdit(latest.enabled, undefined) !== rejected.target)
    return undefined;
  for (const [key, value] of rejected.blockers)
    if (same(latest[key], value)) return undefined;
  return rejected.target;
}

// Exit decisions are independent of the next PUT. Only settling that
// particular attempt (or withdrawing the value) resolves a field.
function outstanding(draft: Draft, latest: Fields, key: string) {
  const attempt = draft.fields.get(key)?.attempt;
  return attempt && equivalent(key, latest[key], attempt.value);
}

// Carry only independent metadata through same-tab navigation. Never retain
// client JSON, endpoint bindings, or a switch intent in this handoff.
export type Metadata = Record<string, unknown>;

export function unfinishedMetadata(draft: Draft, latest: Fields) {
  return Object.fromEntries(
    independentKeys
      .filter((key) => {
        const value = latest[key];
        const field = draft.fields.get(key);
        // The queued revision may not have reached dispatch. A reversal
        // of an in-flight write also needs a fresh read before dismissal.
        return (
          (field?.attempt?.state === "pending" ||
            !equivalent(key, field?.known, value)) &&
          (key === "tools"
            ? value === null ||
              (Array.isArray(value) &&
                value.every((item) => typeof item === "string"))
            : typeof value === "string")
        );
      })
      .map((key) => [key, latest[key]]),
  );
}

export function pendingMetadata(values: Metadata, actual: object) {
  return Object.fromEntries(
    Object.entries(values).filter(
      ([key, value]) => !equivalent(key, value, (actual as Fields)[key]),
    ),
  );
}

export function resumeMetadata(draft: Draft, values: Metadata) {
  for (const [key, value] of Object.entries(values)) {
    draft.fields.set(key, {
      known: draft.initial[key],
      attempt: { state: "unknown", revision: -1, value },
    });
  }
}

export function prepareEdit(draft: Draft, latest: Fields, revision: number) {
  const fields = editedFields(draft, latest, revision);
  const retry =
    draft.revision === revision || correctedSwitch(draft, latest) !== undefined;
  return {
    fields,
    reconcile: reconcileEdit(draft, latest, fields),
    get unresolved() {
      const hidden = inactive(latest.transport);
      return Object.keys(latest).some(
        (key) =>
          !Object.prototype.hasOwnProperty.call(hidden, key) &&
          outstanding(draft, latest, key),
      );
    },
    retry,
    consume(sending: boolean): SettleEdit | undefined {
      // A verification may be superseded. Commit withdrawals only once
      // this revision reaches dispatch or is verified to be a no-op.
      for (const [key, field] of draft.fields) {
        if (
          field.attempt?.state === "rejected" &&
          equivalent(key, latest[key], field.known)
        )
          delete field.attempt;
      }
      if (
        draft.rejectedSwitch &&
        (enabledEdit(latest.enabled, undefined) !==
          draft.rejectedSwitch.target ||
          retry)
      )
        draft.rejectedSwitch = undefined;
      if (!sending) return;
      draft.enabled = latest.enabled;
      draft.revision = revision;
      const pending = new Map<string, Attempt>();
      const matchesTarget = targetCheck(draft, fields);
      for (const [key, value] of Object.entries(fields)) {
        const attempt: Attempt = { revision, value, state: "pending" };
        if (endpointKeys.includes(key) && key !== "cwd")
          attempt.matchesTarget = matchesTarget;
        pending.set(key, attempt);
        draft.fields.set(key, { known: draft.fields.get(key)?.known, attempt });
      }
      return (outcome, invalid, validationTarget) => {
        // update_client returns the persisted client. An older lost write
        // needs its own value in that snapshot, not just a successful PUT.
        if (draft.revision === revision && typeof outcome === "object") {
          for (const key of independentKeys) {
            const previous = draft.fields.get(key)?.attempt;
            if (
              previous?.state === "unknown" &&
              equivalent(key, previous.value, (outcome as Fields)[key])
            )
              draft.fields.set(key, { known: previous.value });
          }
        }
        if (
          draft.revision === revision &&
          outcome === "rejected" &&
          validationTarget !== undefined &&
          invalid?.size &&
          [...invalid].every((key) => pending.has(key))
        ) {
          draft.rejectedSwitch = {
            target: validationTarget,
            blockers: new Map([...invalid].map((key) => [key, fields[key]])),
          };
        }
        // Even omitted fields of the departed endpoint are reset by a
        // transport PUT. A missing receipt may have done the same, so an
        // explicit switch back must restore its endpoint in either case.
        if (
          outcome !== "rejected" &&
          pending.has("transport") &&
          draft.fields.get("transport")?.attempt === pending.get("transport")
        ) {
          for (const [key, known] of Object.entries(inactive(fields.transport)))
            draft.fields.set(key, { known });
        }
        for (const [key, attempt] of pending) {
          const field = draft.fields.get(key);
          if (field?.attempt !== attempt || attempt.state !== "pending")
            continue;
          if (outcome === "rejected") {
            attempt.state = "rejected";
            // If validation failed as a group, a separate save does
            // not settle the outstanding inputs of that group.
            if (invalid?.has(key)) attempt.issue = "field";
            else if (pending.size > 1) attempt.issue = "group";
          } else if (
            outcome !== "unknown" &&
            acknowledged(key, attempt.value, (outcome as Fields)[key])
          )
            draft.fields.set(key, { known: attempt.value });
          else {
            // A lost receipt invalidates only this field's old baseline.
            attempt.state = "unknown";
            field.known = undefined;
          }
        }
      };
    },
  };
}

// A later revision may still contain a switch write with no receipt.
// Only an explicit subsequent change belongs to the follow-up PUT.
export function queuedChanges(
  sent: Draft,
  latest: Record<string, unknown> | null,
  session: EnabledDraft,
) {
  if (!latest || connectionError(latest) || needsBindingInput(sent, latest))
    return null;
  const before = enabledEdit(sent.enabled, undefined);
  const enabled = enabledEdit(latest.enabled, before ?? undefined);
  if (enabled === null) return null;
  const changes = editedFields(sent, latest);
  const target = enabled ?? correctedSwitch(sent, latest);
  if (target !== undefined) changes.enabled = target;
  const reconcile = reconcileEdit(sent, latest, changes);
  // As in the open editor, lastSent is cleared by an explicit switch
  // edit. On departure, verify a reselected target before retrying it.
  if (
    target === undefined &&
    session.current === undefined &&
    session.lastSent === undefined &&
    before != null &&
    enabledEdit(latest.enabled, undefined) === before
  ) {
    changes.enabled = before;
    return {
      fields: changes,
      reconcile(current: object) {
        const actual = (current as Fields).enabled;
        if (typeof actual !== "boolean") return null;
        if (actual === before) delete changes.enabled;
        return reconcile ? reconcile(current) : changes;
      },
    };
  }
  return { fields: changes, reconcile };
}
