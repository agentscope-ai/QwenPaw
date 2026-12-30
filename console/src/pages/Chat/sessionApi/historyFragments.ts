interface HistoryContentFragment {
  content_start: number;
  content_end: number;
  content_total: number;
  text_content_index?: number;
  text_start?: number;
  text_end?: number;
  text_total?: number;
  serialized_content_index?: number;
  serialized_start?: number;
  serialized_end?: number;
  serialized_total?: number;
  serialized_fragment?: string;
  serialized_fragments?: string[];
}

export type FragmentedMessage = {
  content?: unknown;
  metadata?: unknown;
};

export const getHistoryContentFragment = (
  message: FragmentedMessage,
): HistoryContentFragment | undefined => {
  const metadata = message.metadata as Record<string, unknown> | undefined;
  const value = metadata?.qwenpaw_history_fragment;
  if (!value || typeof value !== "object") return undefined;
  const fragment = value as Partial<HistoryContentFragment>;
  if (
    typeof fragment.content_start !== "number" ||
    typeof fragment.content_end !== "number" ||
    typeof fragment.content_total !== "number" ||
    !Number.isSafeInteger(fragment.content_start) ||
    !Number.isSafeInteger(fragment.content_end) ||
    fragment.content_start < 0 ||
    fragment.content_end <= fragment.content_start ||
    fragment.content_end > fragment.content_total
  ) {
    return undefined;
  }
  return fragment as HistoryContentFragment;
};

// Transcript offsets count Unicode code points, not UTF-16 code units.
function skipCharacters(text: string, count: number) {
  let offset = 0;
  for (const character of text) {
    if (count-- <= 0) break;
    offset += character.length;
  }
  return text.slice(offset);
}

type Block = { value: unknown; slice?: HistoryContentFragment };

function blocksOf(content: unknown[], position: HistoryContentFragment) {
  const blocks = new Map<number, Block>();
  if (
    position.content_end - position.content_start !==
    content.length + Number(position.serialized_start !== undefined)
  )
    return null;
  const serialized =
    position.serialized_start === undefined
      ? undefined
      : position.serialized_content_index ?? position.content_start;
  let cursor = 0;
  for (
    let index = position.content_start;
    index < position.content_end;
    index++
  ) {
    const opaque = index === serialized;
    blocks.set(index, {
      value: opaque ? undefined : content[cursor++],
      slice:
        opaque || index === position.text_content_index ? position : undefined,
    });
  }
  return blocks;
}

function joinBlock(
  left: Block,
  right: Block,
  project?: (part: unknown) => unknown,
): Block | null {
  if (!right.slice) return right;
  // The SDK and transcript share no content revision. A serialized tail
  // cannot validate a complete cached block or a tail from a prior read.
  // Only an earlier server slice can supply its missing prefix.
  if (
    right.slice.serialized_start !== undefined &&
    right.slice.serialized_end === right.slice.serialized_total &&
    (left.slice?.serialized_end === undefined ||
      left.slice.serialized_end === left.slice.serialized_total)
  )
    return right;
  if (!left.slice) return left;
  const a = left.slice;
  const b = right.slice;
  const opaque = a.serialized_start !== undefined;
  const start = opaque ? a.serialized_start : a.text_start;
  const end = opaque ? a.serialized_end : a.text_end;
  const next = opaque ? b.serialized_start : b.text_start;
  const last = opaque ? b.serialized_end : b.text_end;
  const total = opaque ? a.serialized_total : a.text_total;
  if (
    start === undefined ||
    end === undefined ||
    next === undefined ||
    last === undefined ||
    total === undefined ||
    total !== (opaque ? b.serialized_total : b.text_total)
  )
    return null;
  if (next < start) return joinBlock(right, left, project);
  if (end < next) return null;
  if (end >= last) return left;
  const complete = start === 0 && last === total;
  if (opaque) {
    const parts = (f: HistoryContentFragment) =>
      f.serialized_fragments ??
      (typeof f.serialized_fragment === "string"
        ? [f.serialized_fragment]
        : []);
    const prefix = parts(a);
    const suffix = parts(b);
    if (!prefix.length || !suffix.length) return null;
    if (end > next) {
      const overlap = skipCharacters(prefix.join(""), next - start);
      if (!suffix.join("").startsWith(overlap)) return null;
    }
    const fragments = [
      ...prefix,
      ...(end === next
        ? suffix
        : [skipCharacters(suffix.join(""), end - next)]),
    ];
    if (complete) {
      try {
        const value: unknown = JSON.parse(fragments.join(""));
        return { value: project ? project(value) : value };
      } catch {
        throw new Error("Invalid history attachment");
      }
    }
    const slice = {
      ...a,
      serialized_end: last,
      serialized_fragments: fragments,
    };
    delete slice.serialized_fragment;
    return { value: undefined, slice };
  }
  const older = left.value as { text?: string };
  const newer = right.value as { text?: string };
  if (typeof older?.text !== "string" || typeof newer?.text !== "string")
    return null;
  if (
    end > next &&
    !newer.text.startsWith(skipCharacters(older.text, next - start))
  )
    return null;
  return {
    value: {
      ...newer,
      text: older.text + skipCharacters(newer.text, end - next),
    },
    slice: complete ? undefined : { ...a, text_end: last },
  };
}

// A preview may preserve the reader's place while the server cursor is
// outstanding. It is never a source of bytes for a subsequent page.
const previews = new WeakMap<FragmentedMessage, FragmentedMessage>();
function serverPart<T extends FragmentedMessage>(item: T): T {
  return (previews.get(item) as T | undefined) ?? item;
}
export function isPreview(item: FragmentedMessage) {
  return previews.has(item);
}

function matchesSuffix(
  full: string,
  tail: string,
  start: number | undefined,
  end: number | undefined,
  total: number | undefined,
) {
  if (
    !start ||
    !Number.isSafeInteger(start) ||
    start < 0 ||
    end !== total ||
    !tail ||
    !full.endsWith(tail)
  )
    return false;
  // Count code points without allocating an array for a multi-MiB reply.
  let codePoints = 0;
  let offset = 0;
  for (const character of full) {
    if (codePoints === start && offset !== full.length - tail.length)
      return false;
    offset += character.length;
    codePoints++;
  }
  return codePoints === total && start < codePoints;
}

// A live SDK message has no fragment range. Only reuse its prefix if
// every block in the incoming suffix still agrees with the same output.
function restoreLivePrefix<T extends FragmentedMessage>(
  full: unknown[],
  newer: T,
  position: HistoryContentFragment,
): T | null {
  const {
    content_start: start,
    content_end: end,
    content_total: total,
  } = position;
  if (total !== full.length || end !== total || !Array.isArray(newer.content))
    return null;
  const suffix = blocksOf(newer.content, position);
  if (
    !suffix ||
    (position.text_start !== undefined && position.text_content_index !== start)
  )
    return null;
  const content = full.slice(0, start);
  for (const [index, block] of suffix) {
    const old = full[index] as { type?: string; text?: string };
    const fresh = block.value as { type?: string; text?: string };
    if (old?.type === "text" && fresh?.type === "text") {
      if (typeof old.text !== "string" || typeof fresh.text !== "string")
        return null;
      if (
        block.slice
          ? !matchesSuffix(
              old.text,
              fresh.text,
              position.text_start,
              position.text_end,
              position.text_total,
            )
          : old.text !== fresh.text
      )
        return null;
      content.push({ ...fresh, text: old.text });
    } else {
      return null;
    }
  }
  const metadata = { ...(newer.metadata as Record<string, unknown>) };
  delete metadata.qwenpaw_history_fragment;
  return { ...newer, content, metadata };
}

export function mergeContentFragments<T extends FragmentedMessage>(
  older: T,
  newer: T,
  projectAttachment?: (part: unknown) => unknown,
): T | null {
  older = serverPart(older);
  newer = serverPart(newer);
  const a = getHistoryContentFragment(older);
  const b = getHistoryContentFragment(newer);
  if (
    !a &&
    b &&
    Array.isArray(older.content) &&
    !(older.metadata as Record<string, unknown> | undefined)
      ?.qwenpaw_history_fragment &&
    b.serialized_start === undefined &&
    (b.content_start > 0 || b.text_start)
  ) {
    const preview = restoreLivePrefix(older.content, newer, b);
    if (preview) previews.set(preview, newer);
    return preview;
  }
  if (
    !a ||
    !b ||
    a.content_total !== b.content_total ||
    a.content_end < b.content_start ||
    b.content_end < a.content_start ||
    !Array.isArray(older.content) ||
    !Array.isArray(newer.content)
  )
    return null;
  const blocks = blocksOf(older.content, a);
  const incoming = blocksOf(newer.content, b);
  if (!blocks || !incoming) return null;
  for (const [index, block] of incoming) {
    const existing = blocks.get(index);
    const merged = existing
      ? joinBlock(existing, block, projectAttachment)
      : block;
    if (!merged) return null;
    blocks.set(index, merged);
  }
  const start = Math.min(a.content_start, b.content_start);
  const end = Math.max(a.content_end, b.content_end);
  const content: unknown[] = [];
  // A backwards cursor finishes the open block before starting the next.
  // Keep its absolute position even after whole blocks have been appended.
  let pending: HistoryContentFragment | undefined;
  for (let index = start; index < end; index++) {
    const block = blocks.get(index);
    if (!block) return null;
    if (block.slice) {
      if (pending) return null;
      pending = { ...block.slice };
      if (pending.serialized_start !== undefined && index !== start)
        pending.serialized_content_index = index;
    }
    if (block.value !== undefined) content.push(block.value);
  }
  return {
    ...newer,
    content,
    metadata: {
      ...(newer.metadata ?? {}),
      qwenpaw_history_fragment: {
        ...pending,
        content_start: start,
        content_end: end,
        content_total: a.content_total,
      },
    },
  };
}

export function needsEarlierContent(message?: FragmentedMessage) {
  const fragment = message && getHistoryContentFragment(serverPart(message));
  return Boolean(
    fragment &&
      (fragment.content_start ||
        fragment.text_start ||
        fragment.serialized_start),
  );
}
