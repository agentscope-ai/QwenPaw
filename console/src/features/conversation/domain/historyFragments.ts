import type { Message, TranscriptPosition } from "../../../api/types/chat";

/** Live positions contain turn_id/ordinal before persistence assigns turn_seq. */
export function getTranscriptTurnId(
  message: Pick<Message, "metadata">,
): string | undefined {
  const metadata = message.metadata as Record<string, unknown> | undefined;
  const position = metadata?.qwenpaw_transcript_position as
    | Record<string, unknown>
    | undefined;
  return typeof position?.turn_id === "string" && position.turn_id
    ? position.turn_id
    : undefined;
}

export const getTranscriptPosition = (
  message?: Pick<Message, "metadata">,
): TranscriptPosition | undefined => {
  const metadata = message?.metadata as Record<string, unknown> | undefined;
  const position = metadata?.qwenpaw_transcript_position;
  if (!position || typeof position !== "object") return undefined;
  const candidate = position as Partial<TranscriptPosition>;
  if (
    typeof candidate.turn_id !== "string" ||
    typeof candidate.turn_seq !== "number" ||
    typeof candidate.ordinal !== "number"
  ) {
    return undefined;
  }
  return candidate as TranscriptPosition;
};

export interface HistoryContentFragment {
  content_start: number;
  content_end: number;
  content_total: number;
  text_content_index?: number;
  text_start?: number;
  text_end?: number;
  text_total?: number;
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
    typeof fragment.content_total !== "number"
  ) {
    return undefined;
  }
  return fragment as HistoryContentFragment;
};

/** Full block coverage with no unresolved text or serialized sub-fragments. */
export function isCompleteHistoryMessage(message: FragmentedMessage): boolean {
  const fragment = getHistoryContentFragment(message);
  return (
    !fragment ||
    (fragment.content_start === 0 &&
      fragment.content_end === fragment.content_total &&
      fragment.text_start === undefined &&
      fragment.serialized_start === undefined)
  );
}

export const mergeContentFragments = <T extends FragmentedMessage>(
  older: T,
  newer: T,
): T | null => {
  const olderFragment = getHistoryContentFragment(older);
  const newerFragment = getHistoryContentFragment(newer);
  if (
    !olderFragment ||
    !newerFragment ||
    olderFragment.content_total !== newerFragment.content_total
  ) {
    return null;
  }

  const serializedParts = (fragment: HistoryContentFragment) => {
    if (
      Array.isArray(fragment.serialized_fragments) &&
      fragment.serialized_fragments.every((part) => typeof part === "string")
    ) {
      return fragment.serialized_fragments;
    }
    return typeof fragment.serialized_fragment === "string"
      ? [fragment.serialized_fragment]
      : null;
  };
  const olderSerialized = serializedParts(olderFragment);
  const newerSerialized = serializedParts(newerFragment);
  const serializedFragment =
    olderSerialized !== null &&
    newerSerialized !== null &&
    olderFragment.serialized_total === newerFragment.serialized_total &&
    olderFragment.serialized_end === newerFragment.serialized_start &&
    olderFragment.content_start === newerFragment.content_start &&
    olderFragment.content_end === newerFragment.content_end;
  if (serializedFragment) {
    const fragments = [...olderSerialized, ...newerSerialized];
    const position: HistoryContentFragment = {
      ...newerFragment,
      serialized_start: olderFragment.serialized_start,
      serialized_fragments: fragments,
    };
    delete position.serialized_fragment;
    let content: unknown[] = [];
    if (
      position.serialized_start === 0 &&
      position.serialized_end === position.serialized_total
    ) {
      try {
        content = [JSON.parse(fragments.join(""))];
      } catch {
        return null;
      }
      delete position.serialized_start;
      delete position.serialized_end;
      delete position.serialized_total;
      delete position.serialized_fragment;
      delete position.serialized_fragments;
    }
    return {
      ...newer,
      content,
      metadata: {
        ...((newer.metadata as Record<string, unknown> | null) ?? {}),
        qwenpaw_history_fragment: position,
      },
    };
  }

  const olderContent = Array.isArray(older.content) ? older.content : null;
  const newerContent = Array.isArray(newer.content) ? newer.content : null;
  if (!olderContent || !newerContent) return null;

  const textFragment =
    olderFragment.text_content_index === newerFragment.text_content_index &&
    olderFragment.text_total === newerFragment.text_total &&
    olderFragment.text_end === newerFragment.text_start &&
    olderFragment.content_start === newerFragment.content_start &&
    olderFragment.content_end === newerFragment.content_end &&
    olderContent.length === 1 &&
    newerContent.length === 1;
  if (textFragment) {
    const olderBlock = olderContent[0] as Record<string, unknown>;
    const newerBlock = newerContent[0] as Record<string, unknown>;
    if (
      typeof olderBlock?.text !== "string" ||
      typeof newerBlock?.text !== "string"
    ) {
      return null;
    }
    const position = {
      ...newerFragment,
      text_start: olderFragment.text_start,
    };
    if (
      position.text_start === 0 &&
      position.text_end === position.text_total
    ) {
      delete position.text_content_index;
      delete position.text_start;
      delete position.text_end;
      delete position.text_total;
    }
    return {
      ...newer,
      content: [
        {
          ...newerBlock,
          text: olderBlock.text + newerBlock.text,
        },
      ],
      metadata: {
        ...((newer.metadata as Record<string, unknown> | null) ?? {}),
        qwenpaw_history_fragment: position,
      },
    };
  }

  if (olderFragment.content_end !== newerFragment.content_start) return null;
  // Complete each block before combining ranges, preserving missing slices.
  if (
    olderFragment.text_start !== undefined ||
    newerFragment.text_start !== undefined ||
    olderFragment.serialized_start !== undefined ||
    newerFragment.serialized_start !== undefined
  )
    return null;
  const metadata = {
    ...((newer.metadata as Record<string, unknown> | null) ?? {}),
    qwenpaw_history_fragment: {
      content_start: olderFragment.content_start,
      content_end: newerFragment.content_end,
      content_total: newerFragment.content_total,
    },
  };
  return {
    ...newer,
    content: [...olderContent, ...newerContent],
    metadata,
  };
};
