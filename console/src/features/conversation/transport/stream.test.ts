import { describe, expect, it, vi } from "vitest";
import { consumeConversationStream } from "./stream";

function response(text: string) {
  const bytes = new TextEncoder().encode(text);
  return new Response(
    new ReadableStream<Uint8Array>({
      start(controller) {
        for (const byte of bytes) controller.enqueue(new Uint8Array([byte]));
        controller.close();
      },
    }),
  );
}

describe("conversation SSE reader", () => {
  it("does not complete an active response on a repeated older terminal frame", async () => {
    const first =
      'data: {"object":"response","id":"one","sequence_number":1,"status":"completed"}\n\n';
    const second =
      'data: {"object":"response","id":"two","sequence_number":1,"status":"in_progress"}\n\n';
    const accept = vi.fn();
    expect(
      await consumeConversationStream(
        response(first + second + first),
        new AbortController().signal,
        accept,
      ),
    ).toBe("disconnected");
    expect(accept).toHaveBeenCalledTimes(2);
  });

  it("surfaces backend SSE errors and recognizes the backend cancellation status", async () => {
    await expect(
      consumeConversationStream(
        response('data: {"error":"replay unavailable"}\n\n'),
        new AbortController().signal,
        () => {},
      ),
    ).rejects.toThrow("replay unavailable");
    expect(
      await consumeConversationStream(
        response('data: {"object":"response","status":"cancelled"}\n\n'),
        new AbortController().signal,
        () => {},
      ),
    ).toBe("terminal");
  });
  it("decodes split UTF-8, CRLF and multiline data and drains events after terminal", async () => {
    const events: unknown[] = [];
    const result = await consumeConversationStream(
      response(
        ': heartbeat\r\ndata: {"object":"content",\r\ndata: "text":"你好"}\r\n\r\ndata: {"object":"response","status":"completed"}\n\ndata: {"type":"usage","tokens":3}\n\n',
      ),
      new AbortController().signal,
      (event) => events.push(event),
    );
    expect(result).toBe("terminal");
    expect(events).toEqual([
      { object: "content", text: "你好" },
      { object: "response", status: "completed" },
      { type: "usage", tokens: 3 },
    ]);
  });

  it.each([
    "",
    "data: [DONE]\n\n",
    'data: {"object":"message","status":"completed"}\n\n',
    'data: {"object":"response","status":"completed"}',
  ])(
    "does not infer a settled run from an incomplete or non-response stream",
    async (text) => {
      expect(
        await consumeConversationStream(
          response(text),
          new AbortController().signal,
          () => {},
        ),
      ).toBe("disconnected");
    },
  );

  it("requires reconciliation when replay overflows even if a terminal envelope follows", async () => {
    const text =
      'data: {"type":"reconnect_required"}\n\ndata: {"object":"response","status":"completed"}\n\n';
    expect(
      await consumeConversationStream(
        response(text),
        new AbortController().signal,
        () => {},
      ),
    ).toBe("disconnected");
  });

  it("does not retain a previous terminal marker after a newer active response", async () => {
    const text =
      'data: {"object":"response","status":"completed"}\n\ndata: {"object":"response","status":"in_progress"}\n\n';
    expect(
      await consumeConversationStream(
        response(text),
        new AbortController().signal,
        () => {},
      ),
    ).toBe("disconnected");
  });

  it("cancels the reader promptly when an attached stream has no data", async () => {
    const controller = new AbortController();
    const cancel = vi.fn();
    const stream = new ReadableStream<Uint8Array>({ cancel });
    const pending = consumeConversationStream(
      new Response(stream),
      controller.signal,
      () => {},
    );
    controller.abort();
    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
    expect(cancel).toHaveBeenCalledOnce();
  });
});

it("stops delivering buffered frames when the first event closes the visit", async () => {
  const owner = new AbortController();
  const accept = vi.fn(() => owner.abort());
  const chunk =
    'data: {"type":"heartbeat"}\n\ndata: {"type":"rate_limited"}\n\n';
  await expect(
    consumeConversationStream(new Response(chunk), owner.signal, accept),
  ).rejects.toMatchObject({ name: "AbortError" });
  expect(accept).toHaveBeenCalledExactlyOnceWith({ type: "heartbeat" });
});

it("releases an unread response delivered after cancellation", async () => {
  const owner = new AbortController();
  const cancel = vi.fn();
  const body = new ReadableStream<Uint8Array>({ cancel });
  owner.abort();
  await expect(
    consumeConversationStream(new Response(body), owner.signal, vi.fn()),
  ).rejects.toMatchObject({ name: "AbortError" });
  expect(cancel).toHaveBeenCalledOnce();
  expect(body.locked).toBe(false);
});

it("unlocks malformed streams before pending source cleanup completes", async () => {
  let release!: () => void;
  const cleanup = new Promise<void>((resolve) => {
    release = resolve;
  });
  const cancel = vi.fn(() => cleanup);
  const body = new ReadableStream({
    start(controller) {
      controller.enqueue(new TextEncoder().encode("data: bad\n\n"));
    },
    cancel,
  });
  const result = consumeConversationStream(
    new Response(body),
    new AbortController().signal,
    vi.fn(),
  ).catch((error: unknown) => error);
  try {
    await vi.waitFor(() => expect(cancel).toHaveBeenCalledOnce());
    expect(body.locked).toBe(false);
  } finally {
    release();
    expect(await result).toBeInstanceOf(SyntaxError);
  }
});
