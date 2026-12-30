export interface SdkCancellationInput {
  session_id: string;
  chatSessionId?: string;
  abort?: () => void;
}

interface CancelSdkChatRequestOptions {
  resolveBackendSessionId: (sessionId: string) => string | null | undefined;
  stopChat: (sessionId: string) => Promise<{ stopped: boolean }>;
  onError?: (error: unknown) => void;
}

/** Request backend cancellation and let the SDK consume the original SSE terminal. */
export async function cancelSdkChatRequest(
  input: SdkCancellationInput,
  options: CancelSdkChatRequestOptions,
): Promise<boolean> {
  // Stop addresses the backend Chat resource (UUID), not its runtime session_id.
  const chatId = input.chatSessionId || input.session_id;
  const backendSessionId = options.resolveBackendSessionId(chatId) || chatId;

  if (!backendSessionId)
    throw new Error("Missing chat identity for cancellation");

  try {
    const result = await options.stopChat(backendSessionId);
    return result.stopped;
  } catch (error) {
    options.onError?.(error);
    throw error;
  }
}

/** Bind a cancel to its SDK transport, including while its response headers are pending. */
export class ChatRunCancellation {
  private readonly ids = new WeakMap<AbortSignal, Promise<string | null>>();

  private readonly pendingStops = new Map<string, object>();

  bind(
    key: string,
    signal: AbortSignal | undefined,
    response: Promise<Response>,
  ) {
    this.pendingStops.delete(key);
    if (signal) {
      this.ids.set(
        signal,
        response.then(
          (value) => value.headers?.get("X-QwenPaw-Run-Id") ?? null,
          () => null,
        ),
      );
    }
    return response;
  }

  /** Apply a stop acknowledgement only until the next transport starts for this chat. */
  async confirmStop(key: string, stop: () => Promise<boolean>) {
    const attempt = {};
    this.pendingStops.set(key, attempt);
    try {
      return (await stop()) && this.pendingStops.get(key) === attempt;
    } finally {
      if (this.pendingStops.get(key) === attempt) this.pendingStops.delete(key);
    }
  }

  isStopping(key: string) {
    return this.pendingStops.has(key);
  }

  get(signal?: AbortSignal) {
    return signal && this.ids.get(signal);
  }
}
