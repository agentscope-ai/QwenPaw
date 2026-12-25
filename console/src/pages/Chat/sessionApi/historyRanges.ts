import type { IAgentScopeRuntimeWebUIMessage as Bubble } from "@agentscope-ai/chat";
import type { ChatHistoryMetadata } from "../../../api";
import {
  hasHistoryQuestion,
  historyPagingId,
  responseTurnId,
  withoutWriter,
} from "../chatHistoryRefresh";
import {
  boundHistoryRows,
  splitHistoryMessagesIntoTurnRows,
} from "../historyMessageWindowStore";
import { positionOf, stored } from "./historyAssembly";
import { needsEarlierContent } from "./historyFragments";

type Range = { messages: Bubble[]; page?: ChatHistoryMetadata };
type Join = (left: Bubble[], right: Bubble[]) => Bubble[];
export type PageResult = {
  messages: Bubble[];
  noMore: boolean;
  pageMessages?: Bubble[];
  nextBefore?: string | null;
  pendingForwardFill?: boolean;
};

/** Where to read on backwards in a turn that forward paging has begun. */
type ForwardCursor = {
  boundary: string;
  before: string;
  /** Its first message here is a slice that lacks its beginning. */
  open?: boolean;
  /** The turn, and a stored message of it to page forward from. */
  turnId?: string;
  after?: string;
};

function turn(m: Bubble) {
  return positionOf(m)?.turn_id ?? responseTurnId(m);
}
function same(a: Bubble, b: Bubble) {
  return (
    a.role === b.role &&
    (a.id === b.id ||
      (a.role === "assistant" && turn(a) && turn(a) === turn(b)) ||
      (historyPagingId(a) &&
        historyPagingId(a) === historyPagingId(b) &&
        positionOf(a)?.ordinal === positionOf(b)?.ordinal))
  );
}

/** Retain page membership separately from the immutable messages. Only an
 * overlapping turn can extend the newest range, never a distant jump. */
export class HistoryRanges {
  private pages: Range[];
  private latest: Range;

  private readonly join: Join;
  forwardFragment?: ForwardCursor & { messages: Bubble[] };
  /** The last turn read forward, while `boundary` is the last user message. */
  forwardTurn?: { boundary: string; after: string };
  constructor(
    messages: Bubble[],
    page: ChatHistoryMetadata | undefined,
    join: Join,
  ) {
    this.join = join;
    this.latest = { messages, page };
    this.pages = [this.latest];
  }
  get browsing() {
    return this.current !== this.latest;
  }
  get current() {
    return this.pages[this.pages.length - 1];
  }
  /** The message to page forward from, for a caller that has `target`. */
  forwardAfter(target?: string) {
    const turn = this.forwardTurn;
    return turn && turn.boundary === target ? turn.after : target;
  }
  hasCompleteHead(head: Bubble) {
    const old = this.latest.messages.find((m) => same(m, head));
    if (!old) return false;
    const data = old.cards?.[0]?.data;
    const target = head.cards?.[0]?.data;
    const id = (target?.input ?? target?.output)?.[0]?.id;
    const item = (data?.input ?? data?.output)?.find(
      (m: { id: string }) => m.id === id,
    );
    return Boolean(item && !needsEarlierContent(item));
  }

  /** Polls replace the covered interval. Durable messages earlier in
   * the leading turn belong to the uncovered prefix, even when loading the
   * question has already advanced the reading cursor past that turn. */
  refresh(messages: Bubble[], page: ChatHistoryMetadata, pending: boolean) {
    const keepReading = this.browsing || pending;
    const head = messages[0];
    const start = head && positionOf(head);
    const old = this.latest;
    let latest: Range = { messages, page };
    if (page.has_more && head?.role === "assistant" && start) {
      const prefix = old.messages.filter(
        (m) => stored(m) && turn(m) === start.turn_id,
      );
      const reply = prefix.find((m) => m.role === "assistant");
      const first = reply && positionOf(reply);
      if (
        first &&
        first.turn_seq === start.turn_seq &&
        first.ordinal <= start.ordinal
      ) {
        const earlier = prefix.flatMap((item) => {
          if (item.role === "user") return [item];
          const cards = item.cards?.map((card) => {
            if (!card.data?.output) return card;
            const output = card.data.output.filter(
              (o: {
                metadata?: {
                  qwenpaw_transcript_position?: { ordinal: number };
                };
              }) =>
                (o.metadata?.qwenpaw_transcript_position?.ordinal ?? Infinity) <
                start.ordinal,
            );
            return { ...card, data: { ...card.data, output } };
          });
          return cards?.[0]?.data?.output?.length ? [{ ...item, cards }] : [];
        });
        if (earlier.length) {
          const joined = this.join(earlier, messages);
          // When a preceding turn has fallen outside the new range, its
          // exhausted cursor no longer describes the visible boundary.
          latest = {
            messages: joined,
            page: earlier[0] === old.messages[0] ? old.page : page,
          };
        }
      }
    }
    this.latest = latest;
    this.align(old.messages);
    if (!keepReading) this.pages = [latest];
    return latest;
  }
  containsLatest(target: string) {
    return hasHistoryQuestion(this.latest.messages, target);
  }
  jump(messages: Bubble[], page: ChatHistoryMetadata, isLatest: boolean) {
    if (isLatest) {
      this.refresh(messages, page, false);
      return this.restore();
    }
    this.pages = [{ messages, page }];
    this.forwardFragment = undefined;
    this.forwardTurn = undefined;
    return this.current;
  }
  restore() {
    this.pages = [this.latest];
    this.forwardFragment = undefined;
    this.forwardTurn = undefined;
    return this.latest;
  }
  // Capture aliases without ever caching an SDK writer or placeholder.
  align(visible: Bubble[]) {
    this.latest.messages = this.latest.messages.map((item) => {
      const candidates = visible.filter((m) => stored(m) && same(m, item));
      const alias = candidates.length === 1 ? candidates[0] : undefined;
      return alias && alias.id !== item.id ? { ...item, id: alias.id } : item;
    });
  }

  /** Commit a page only after assembly and validation succeeded. */
  prepend(messages: Bubble[], page: ChatHistoryMetadata, accumulate: boolean) {
    const fromLatest = accumulate && !this.browsing;
    const previous = this.current.messages;
    const boundary = accumulate ? previous : previous.slice(0, 1);
    const joined = this.join(messages, boundary);
    const visible = accumulate
      ? boundHistoryRows(
          splitHistoryMessagesIntoTurnRows(joined),
          "oldest",
        ).flat()
      : joined;
    this.extendLatest(messages, joined, page, boundary);
    const range = { messages: visible, page };
    if (accumulate) this.pages[this.pages.length - 1] = range;
    else this.pages.push(range);
    // Older turns that only extend the latest page do not leave it.
    if (fromLatest && visible.length === joined.length) this.latest = range;
    if (this.pages.length > 4) this.pages.shift();

    return visible;
  }

  /** Forward paging reads a new turn from the end. Until its first
   * question is complete it owns a separate backwards cursor. */
  append(
    messages: Bubble[],
    page: ChatHistoryMetadata,
    continuation: string | undefined,
    next?: ForwardCursor,
  ) {
    const suffix =
      continuation && this.forwardFragment?.before === continuation
        ? this.forwardFragment.messages
        : [];
    const joined = suffix.length ? this.join(messages, suffix) : messages;
    this.extendLatest(messages, joined, page, suffix);
    this.forwardFragment = next ? { ...next, messages: joined } : undefined;
    this.forwardTurn = undefined;
  }

  // Both directions extend exactly the leading incomplete turn. When the
  // overlap is already assembled, reuse it rather than replaying its tail.
  private extendLatest(
    incoming: Bubble[],
    joined: Bubble[],
    page: ChatHistoryMetadata,
    boundary: Bubble[],
  ) {
    const head = this.latest.messages[0];
    if (
      !head ||
      (head.role !== "assistant" &&
        !needsEarlierContent(head.cards?.[0]?.data?.input?.[0]))
    )
      return;
    const belongs = (item: Bubble) =>
      same(item, head) || Boolean(turn(head) && turn(item) === turn(head));
    const prefix = incoming.filter(belongs);
    if (!prefix.length) return;
    const overlap = joined.filter(belongs);
    const cached = this.latest.messages;
    const assembled =
      boundary.includes(head) ||
      (boundary.some((m) => same(m, head)) &&
        overlap[0]?.role === "user" &&
        !needsEarlierContent(overlap[0]?.cards?.[0]?.data?.input?.[0]));
    const next = assembled
      ? [...overlap, ...cached.filter((m) => !overlap.some((o) => same(o, m)))]
      : this.join(prefix, cached);
    this.latest = {
      messages: next,
      page: prefix.length === incoming.length ? page : this.latest.page,
    };
    this.align(cached);
  }

  confirm(assembled: Bubble[]) {
    const first = this.latest.messages[0];
    if (!first) return;
    // Use the confirmed range as-is. Re-merging the latest raw tail
    // could replace an already complete attachment with an opaque slice.
    const start = assembled.findIndex((m) => same(first, m));
    const last = assembled[assembled.length - 1];
    const end = this.latest.messages.findIndex((m) => same(m, last));
    if (start < 0 || end < 0) return;
    const joined = [...assembled, ...this.latest.messages.slice(end + 1)];
    const rows = splitHistoryMessagesIntoTurnRows(joined);
    this.latest = {
      messages: boundHistoryRows(rows, "newest").flat().map(withoutWriter),
      page: this.current.page,
    };
  }
}
