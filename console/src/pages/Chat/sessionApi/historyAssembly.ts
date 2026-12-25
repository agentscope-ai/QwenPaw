import type { IAgentScopeRuntimeWebUIMessage as Bubble } from "@agentscope-ai/chat";
import type { TranscriptPosition } from "../../../api";
import {
  historyPagingId,
  ownsLiveReply,
  receiptIndexes,
  responseTurnId,
} from "../chatHistoryRefresh";

export function positionOf(item: Bubble): TranscriptPosition | undefined {
  const data = item.cards?.[0]?.data;
  const message = data?.input?.[0] ?? data?.output?.[0];
  return message?.metadata?.qwenpaw_transcript_position;
}

export function stored(item: Bubble) {
  return Boolean((item as Bubble & { history?: boolean }).history);
}

// One index per page. A receipt identifies a submission, not every part of a
// multipart question. A duplicated turn cannot donate a display identity.
function indexPage(items: Bubble[], allowLive: boolean) {
  const answers = new Map<string, Bubble | null>();
  for (const [i, item] of items.entries()) {
    if (!stored(item) && !allowLive) continue;
    const previous = items[i - 1];
    const turn =
      responseTurnId(item) ??
      (allowLive &&
      previous &&
      historyPagingId(previous) &&
      ownsLiveReply(previous, item)
        ? positionOf(previous)?.turn_id
        : undefined);
    if (turn) answers.set(turn, answers.has(turn) ? null : item);
  }
  return { items, answers, users: receiptIndexes(items) };
}

type Page = ReturnType<typeof indexPage>;

function aliases(
  page: Page,
  other: Page,
  prepend: boolean,
  ids: Map<Bubble, string>,
  omit: Set<Bubble>,
) {
  for (const [turn, reply] of page.answers) {
    const alias = other.answers.get(turn);
    if (
      reply &&
      alias &&
      !ids.has(reply) &&
      reply.id === "history-turn:" + turn
    )
      ids.set(reply, alias.id);
  }
  for (const [receipt, index] of page.users) {
    const at = other.users.get(receipt);
    if (at === undefined) continue;
    const question = page.items[index],
      alias = other.items[at];
    const durable = historyPagingId(question);
    if (!durable) continue;
    const next = page.items[index + 1];
    const turn =
      positionOf(question)?.turn_id ?? (next && responseTurnId(next));
    const reply = other.items[at + 1];
    if (!turn || !reply || reply.role !== "assistant") continue;
    const remote = historyPagingId(alias);
    const canonical = (id: string) =>
      id === durable || id.startsWith(durable + "-part-");
    if (
      remote &&
      (remote !== durable || !canonical(question.id) || canonical(alias.id))
    )
      continue;
    const matching = other.answers.get(turn) === reply;
    const owned = prepend && ownsLiveReply(alias, reply);
    const sameRequest =
      remote === durable && positionOf(alias)?.turn_id === turn;
    if (!matching && !sameRequest && !owned) continue;
    if (!matching && !sameRequest) {
      // The first SSE event may never arrive. Only a terminal persisted
      // answer and the original submission can identify an empty SDK slot.
      const saved = other.answers.has(turn)
        ? other.answers.get(turn)
        : page.answers.get(turn);
      if (
        !saved ||
        !stored(saved) ||
        saved.msgStatus === "generating" ||
        reply.cards?.length
      )
        continue;
      ids.set(saved, reply.id);
      const prefixReply = page.answers.get(turn);
      if (prefixReply) ids.set(prefixReply, reply.id);
      omit.add(reply);
    }
    if (sameRequest && owned && next && responseTurnId(next) === turn)
      ids.set(next, reply.id);
    ids.set(question, alias.id);
  }
}

/** Join adjacent ranges once, preserving retained display IDs. Sort by
 * persisted turn, including terminal replies that have no output of their own.
 * SDK-only rows stay in their original slots around the overlap. */
export function assembleHistory(
  prefix: Bubble[],
  suffix: Bubble[],
  prepend: boolean,
  combine: (older: Bubble, newer: Bubble) => Bubble,
) {
  const left = indexPage(prefix, false),
    right = indexPage(suffix, prepend);
  const ids = new Map<Bubble, string>(),
    omit = new Set<Bubble>();
  aliases(left, right, prepend, ids, omit);
  aliases(right, left, false, ids, omit);
  const project = (items: Bubble[]) =>
    items
      .filter((item) => !omit.has(item))
      .map((item) => {
        const id = ids.get(item);
        return id && id !== item.id ? { ...item, id } : item;
      });
  const older = project(prefix),
    newer = project(suffix);
  const incoming = new Set(older.map((m) => m.id));
  const start = Math.max(
    0,
    newer.findIndex((m) => incoming.has(m.id)),
  );
  const result = [...newer.slice(0, start), ...older];
  const slots = new Map(result.map((m, i) => [m.id, i]));
  for (const item of newer.slice(start)) {
    const slot = slots.get(item.id);
    if (slot === undefined) {
      slots.set(item.id, result.length);
      result.push(item);
    } else if (result[slot] !== item) {
      result[slot] = combine(result[slot], item);
    }
  }
  // An SDK-only question has no transcript position. Its owned answer
  // may already have acquired one. Order the pair together even if a
  // remote turn arrived while its original submission was disconnected.
  const seq = new Map<string, number>();
  for (const item of result) {
    const p = positionOf(item);
    if (p) seq.set(p.turn_id, p.turn_seq);
  }
  const rank = new Map<string, number>();
  for (const item of result) {
    const order =
      positionOf(item)?.turn_seq ??
      (stored(item) ? seq.get(responseTurnId(item) ?? "") : undefined);
    if (order !== undefined) rank.set(item.id, order);
  }
  for (let i = 1; i < suffix.length; i++) {
    const question = suffix[i - 1],
      reply = suffix[i];
    if (!ownsLiveReply(question, reply)) continue;
    const order = rank.get(reply.id) ?? rank.get(question.id);
    if (order === undefined && !omit.size) continue;
    rank.set(question.id, order ?? -1);
    rank.set(reply.id, order ?? -1);
  }
  const ordinal = (item: Bubble) =>
    positionOf(item)?.ordinal ?? (item.role === "user" ? 0 : Infinity);
  return result.sort((a, b) => {
    const left = rank.get(a.id),
      right = rank.get(b.id);
    return left === undefined || right === undefined
      ? 0
      : left - right || ordinal(a) - ordinal(b);
  });
}
