import { chatApi } from "../../../api/modules/chat";
import type {
  ChatMessagePage,
  ChatUserMessagePage,
} from "../../../api/types/chat";
import type { ConversationRef } from "../domain/history";
export interface UserMessageIndexSource {
  readPage(
    scope: ConversationRef,
    signal: AbortSignal,
    before?: string,
  ): Promise<ChatUserMessagePage>;
}

export interface ReadOnlyHistorySource {
  readAfter?(
    scope: ConversationRef,
    signal: AbortSignal,
    id: string,
    snapshot: string,
  ): Promise<ChatMessagePage>;
  readPage(
    scope: ConversationRef,
    signal: AbortSignal,
    before?: string,
    navigation?: boolean,
  ): Promise<ChatMessagePage>;
}

/** No send, stop, resume, or implicit migration commands are exposed. */
export const conversationHistorySource: ReadOnlyHistorySource = {
  readAfter: (scope, signal, id, snapshot) =>
    chatApi.getChatMessages(scope.chatId, {
      agentId: scope.agentId,
      signal,
      after_message_id: id,
      snapshot,
      limit: 1,
      include_app_owned: false,
    }),
  readPage: (scope, signal, before, navigation) =>
    chatApi.getChatMessages(scope.chatId, {
      agentId: scope.agentId,
      signal,
      before,
      ...(navigation && { navigation }),
      limit: 5,
      include_app_owned: false,
    }),
};

export const conversationUserMessageIndexSource: UserMessageIndexSource = {
  readPage: (scope, signal, before) =>
    chatApi.getChatUserMessages(scope.chatId, {
      agentId: scope.agentId,
      signal,
      before,
      limit: 50,
      include_app_owned: false,
    }),
};
