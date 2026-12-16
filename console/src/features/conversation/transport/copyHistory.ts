import { chatApi } from "../../../api/modules/chat";
import {
  historyIdentity,
  readHistoryRecords,
  mergeHistoryRecords,
  type HistoryRecord,
} from "../domain/history";
import {
  projectConversationRows,
  type ConversationRow,
} from "../domain/conversationRows";
import {
  getTranscriptTurnId,
  getTranscriptPosition,
  isCompleteHistoryMessage,
} from "../domain/historyFragments";
import { conversationCopyText } from "../domain/copyText";

/** Read bounded pages until the captured row is complete; never mutate the visible window. */
export async function readCompleteCopyText(
  row: ConversationRow,
  signal: AbortSignal,
  readPage = chatApi.getChatMessages,
): Promise<string> {
  const scope = row.records[0]?.scope;
  if (
    !scope ||
    row.records.some(
      (record) =>
        record.scope.agentId !== scope.agentId ||
        record.scope.chatId !== scope.chatId,
    )
  )
    throw new Error("Invalid copy scope");
  const turn = row.kind === "response" ? row.turnId : undefined;
  const identities = new Set<string>();
  for (const { message } of row.records) {
    // A live message can have a response-local ID before persistence.
    // Its explicit turn still identifies the reply, unlike an unbound gap.
    if (
      turn &&
      getTranscriptTurnId(message) === turn &&
      !getTranscriptPosition(message)
    )
      continue;
    const id = historyIdentity(message);
    if (id) identities.add(id);
  }
  if (!turn && !identities.size)
    throw new Error("No reliable history identity for copying");
  let records: HistoryRecord[] = [];
  let before: string | undefined;
  let snapshot: string | undefined;
  const cursors = new Set<string>();
  for (;;) {
    signal.throwIfAborted();
    const page = await readPage(scope.chatId, {
      agentId: scope.agentId,
      signal,
      before,
      limit: 100,
      include_app_owned: false,
    });
    signal.throwIfAborted();
    if (page.migration_pending) throw new Error("History is not available yet");
    if (before !== undefined && (!snapshot || page.snapshot !== snapshot))
      throw new Error("History changed while copying; please retry");
    snapshot ??= page.snapshot ?? undefined;
    records = mergeHistoryRecords(
      readHistoryRecords(scope, page.messages, `copy:${before ?? "latest"}`),
      records,
    );
    const projected = projectConversationRows(records);
    const matches = projected.filter(
      (candidate) =>
        candidate.kind === row.kind &&
        (turn
          ? candidate.turnId === turn
          : candidate.records.some(({ message }) => {
              const id = historyIdentity(message);
              return id !== undefined && identities.has(id);
            })),
    );
    if (matches.length > 1)
      throw new Error("Ambiguous history identity for copying");
    const match = matches[0];
    if (
      match &&
      (!match.partial ||
        (!page.has_more &&
          !match.records.some(
            (record) => !isCompleteHistoryMessage(record.message),
          )))
    ) {
      // Older pages can split an apparently continuous reply. Never
      // replace the clipboard with only the surviving part of the row.
      const found = new Set(
        match.records.map(({ message }) => historyIdentity(message)),
      );
      for (const id of identities)
        if (!found.has(id))
          throw new Error("History changed while copying; please retry");
      return conversationCopyText(match);
    }
    if (!page.has_more) throw new Error("Complete message is unavailable");
    if (!page.next_before || cursors.has(page.next_before))
      throw new Error("History pagination did not advance");
    // Only the oldest open row can continue into an older page. Discard
    // unrelated newer turns instead of retaining the whole conversation.
    const index = match ? projected.indexOf(match) : 0;
    const preceding = projected[index - 1];
    records = [
      ...(match && preceding?.kind === "request" ? preceding.records : []),
      ...(match?.records ?? projected[0]?.records ?? []),
    ];
    before = page.next_before;
    cursors.add(before);
  }
}
