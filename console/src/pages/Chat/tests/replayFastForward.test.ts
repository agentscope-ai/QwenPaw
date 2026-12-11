/**
 * Reconnect fast-forward: the backend replays the buffered SSE events on
 * reconnect and terminates the replayed section with a
 * `{"type": "replay_end"}` marker event. Everything before the marker
 * must reach the SDK as a single chunk (instant render, no token-by-token
 * re-animation); everything after must stream through untouched.
 *
 * The marker itself must NEVER appear in the output: the SDK's response
 * builder dereferences `data.object` on every parsed event, so any
 * non-response payload reaching it throws mid-stream and kills all
 * subsequent live tokens. Stripping happens here, at the byte level.
 *
 * Backends without the marker fall back to an idle-timeout flush.
 */
import { afterEach, describe, expect, it, vi } from "vitest";
import { wrapReplayFastForward } from "../replayFastForward";

const encoder = new TextEncoder();
const decoder = new TextDecoder();

const MARKER = 'data: {"type": "replay_end"}\n\n';

/** Build an SSE Response whose chunks are pushed via the returned fns. */
function makeSseResponse(): {
  response: Response;
  push: (text: string) => void;
  close: () => void;
  fail: (error: Error) => void;
  cancelled: ReturnType<typeof vi.fn>;
} {
  let controller!: ReadableStreamDefaultController<Uint8Array>;
  const cancelled = vi.fn();
  const stream = new ReadableStream<Uint8Array>({
    start(c) {
      controller = c;
    },
    cancel: cancelled,
  });
  const response = new Response(stream, {
    status: 200,
    headers: { "Content-Type": "text/event-stream" },
  });
  return {
    response,
    push: (text: string) => controller.enqueue(encoder.encode(text)),
    close: () => controller.close(),
    fail: (error) => controller.error(error),
    cancelled,
  };
}

async function readAllChunks(response: Response): Promise<string[]> {
  const reader = response.body!.getReader();
  const chunks: string[] = [];
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    chunks.push(decoder.decode(value));
  }
  return chunks;
}

describe("wrapReplayFastForward", () => {
  it("flushes all replayed events as one chunk and strips the marker", async () => {
    const { response, push, close } = makeSseResponse();
    const wrapped = wrapReplayFastForward(response, 5000);

    push("data: one\n\n");
    push("data: two\n\n");
    push(MARKER);
    push("data: live\n\n");
    close();

    const chunks = await readAllChunks(wrapped);
    expect(chunks[0]).toBe("data: one\n\ndata: two\n\n");
    expect(chunks.slice(1)).toEqual(["data: live\n\n"]);
    // The marker never reaches the SDK parser.
    expect(chunks.join("")).not.toContain("replay_end");
  });

  it("detects and strips a marker split across chunk boundaries", async () => {
    const { response, push, close } = makeSseResponse();
    const wrapped = wrapReplayFastForward(response, 5000);

    push("data: one\n\n");
    push(MARKER.slice(0, 10));
    push(MARKER.slice(10));
    push("data: live\n\n");
    close();

    const chunks = await readAllChunks(wrapped);
    expect(chunks[0]).toBe("data: one\n\n");
    expect(chunks.slice(1)).toEqual(["data: live\n\n"]);
    expect(chunks.join("")).not.toContain("replay_end");
  });

  it("accepts CRLF event boundaries from Windows fixtures", async () => {
    const { response, push, close } = makeSseResponse();
    const wrapped = wrapReplayFastForward(response, 5000);

    push("data: one\r\n\r\n");
    push('data: {"type": "replay_end"}\r\n\r\n');
    push("data: live\r\n\r\n");
    close();

    const chunks = await readAllChunks(wrapped);
    expect(chunks[0]).toBe("data: one\n\n");
    expect(chunks.slice(1)).toEqual(["data: live\n\n"]);
    expect(chunks.join("")).not.toContain("replay_end");
  });

  it("falls back to an idle-timeout flush when no marker is sent", async () => {
    const { response, push, close } = makeSseResponse();
    const wrapped = wrapReplayFastForward(response, 20);

    push("data: one\n\n");
    push("data: two\n\n");

    const reader = wrapped.body!.getReader();
    const first = await reader.read();
    expect(decoder.decode(first.value)).toBe("data: one\n\ndata: two\n\n");

    // After the fallback flush the stream is passthrough.
    push("data: three\n\n");
    const second = await reader.read();
    expect(decoder.decode(second.value)).toBe("data: three\n\n");

    close();
    const end = await reader.read();
    expect(end.done).toBe(true);
  });

  it("strips a marker arriving after the idle-timeout flush", async () => {
    const { response, push, close } = makeSseResponse();
    const wrapped = wrapReplayFastForward(response, 20);

    push("data: one\n\n");

    const reader = wrapped.body!.getReader();
    const first = await reader.read();
    expect(decoder.decode(first.value)).toBe("data: one\n\n");

    // Late replay tail: marker + live event in the same network chunk.
    push(`${MARKER}data: live\n\n`);
    const second = await reader.read();
    expect(decoder.decode(second.value)).toBe("data: live\n\n");

    close();
    const end = await reader.read();
    expect(end.done).toBe(true);
  });

  it("flushes buffered events when the stream ends without a marker", async () => {
    const { response, push, close } = makeSseResponse();
    const wrapped = wrapReplayFastForward(response, 5000);

    push("data: only\n\n");
    close();

    const chunks = await readAllChunks(wrapped);
    expect(chunks).toEqual(["data: only\n\n"]);
  });

  it("requests one durable resync when replay overflowed", async () => {
    const { response, push, close } = makeSseResponse();
    const onReconnectRequired = vi.fn();
    const wrapped = wrapReplayFastForward(response, 5000, onReconnectRequired);

    push('data: {"type":"reconnect_required","reason":"buffer_overflow"}');
    push("\n\n");
    push('data: {"type":"reconnect_required","reason":"buffer_overflow"}');
    push("\n\n");
    close();

    const chunks = await readAllChunks(wrapped);
    expect(onReconnectRequired).toHaveBeenCalledTimes(1);
    expect(chunks.join("")).toContain("reconnect_required");
  });

  it("forwards a trailing partial event at stream end", async () => {
    const { response, push, close } = makeSseResponse();
    const wrapped = wrapReplayFastForward(response, 5000);

    push("data: one\n\n");
    push(MARKER);
    push("data: partial");
    close();

    const chunks = await readAllChunks(wrapped);
    expect(chunks.join("")).toBe("data: one\n\ndata: partial");
  });

  it("returns the response unchanged when there is no body or not ok", () => {
    const bad = new Response(null, { status: 500 });
    expect(wrapReplayFastForward(bad, 100)).toBe(bad);
  });
});

const frame = (payload: unknown) => `data: ${JSON.stringify(payload)}\n\n`;
const header = {
  object: "response",
  id: "run",
  status: "in_progress",
  created_at: 1,
};
const reasoning = {
  object: "message",
  id: "reason",
  type: "reasoning",
  role: "assistant",
  content: [{ type: "text", text: "thinking" }],
};
const answer = {
  object: "message",
  id: "answer",
  type: "message",
  role: "assistant",
  content: [{ type: "text", text: "visible answer" }],
};
const payloads = (chunks: string[]) =>
  chunks
    .join("")
    .trim()
    .split("\n\n")
    .map((event) => JSON.parse(event.slice(6)));

describe("materialized reconnect publication", () => {
  afterEach(() => vi.useRealTimers());

  it("holds a slow prefix and publishes one response before the same-chunk live tail", async () => {
    vi.useFakeTimers();
    const source = makeSseResponse();
    const wrapped = wrapReplayFastForward(source.response, "materialized");
    const chunks: string[] = [];
    const reading = (async () => {
      const reader = wrapped.body!.getReader();
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        chunks.push(decoder.decode(value));
      }
    })();
    source.push(frame({ ...header, output: [] }) + frame(reasoning));
    await vi.advanceTimersByTimeAsync(1000);
    expect(chunks).toEqual([]);
    const delta = {
      object: "content",
      type: "text",
      msg_id: "answer",
      delta: true,
      text: " next",
    };
    source.push(
      frame(answer) + frame({ ...header, output: [] }) + MARKER + frame(delta),
    );
    source.close();
    await reading;
    expect(payloads(chunks)).toEqual([
      { ...header, output: [reasoning, answer] },
      delta,
    ]);
  });

  it.each(["completed", "failed", "cancelled"])(
    "publishes a complete %s response without losing metadata or output",
    async (status) => {
      const source = makeSseResponse();
      const reading = readAllChunks(
        wrapReplayFastForward(source.response, "materialized"),
      );
      const metadata = {
        turn_id: "turn",
        qwenpaw_model_fallbacks: [{ type: "model_fallback" }],
        qwenpaw_media_omitted: { count: 2 },
      };
      source.push(frame({ ...header, metadata, output: [] }) + frame(answer));
      source.push(
        frame({
          ...header,
          metadata,
          status,
          output: [],
          error: status === "failed" ? { message: "failed" } : undefined,
        }) + MARKER,
      );
      source.close();
      expect(payloads(await reading)).toEqual([
        {
          ...header,
          metadata,
          status,
          output: [answer],
          ...(status === "failed" ? { error: { message: "failed" } } : {}),
        },
      ]);
    },
  );

  it("folds tool argument deltas with the existing SDK contract", async () => {
    const source = makeSseResponse();
    const reading = readAllChunks(
      wrapReplayFastForward(source.response, "materialized"),
    );
    const tool = {
      object: "message",
      id: "tool",
      type: "tool_call",
      role: "assistant",
      content: [],
    };
    const delta = {
      object: "content",
      type: "data",
      msg_id: "tool",
      index: 0,
      delta: true,
    };
    source.push(frame({ ...header, output: [] }) + frame(tool));
    source.push(
      frame({ ...delta, data: { arguments: '{"x":' } }) +
        frame({ ...delta, data: { arguments: "1}" } }) +
        MARKER,
    );
    source.close();
    expect(payloads(await reading)[0].output).toEqual([
      { ...tool, content: [{ ...delta, data: { arguments: '{"x":1}' } }] },
    ]);
  });

  it.each(["prefix", "live"])(
    "delivers %s control events immediately and requests resync once",
    async (phase) => {
      const source = makeSseResponse();
      const recover = vi.fn();
      const wrapped = wrapReplayFastForward(
        source.response,
        "materialized",
        recover,
      );
      const reader = wrapped.body!.getReader();
      const controls = [
        { type: "turn_usage", usage: { input_tokens: 7 } },
        {
          object: "message",
          type: "heartbeat",
          metadata: {
            qwenpaw_model_fallbacks: ["fallback"],
            qwenpaw_media_omitted: { count: 1 },
          },
        },
        { type: "reconnect_required", reason: "buffer_overflow" },
      ];
      source.push(frame({ ...header, output: [] }) + frame(reasoning));
      if (phase === "live") {
        source.push(MARKER);
        expect(
          payloads([decoder.decode((await reader.read()).value)])[0].output,
        ).toEqual([reasoning]);
      }
      source.push(controls.map(frame).join(""));
      const received = [];
      for (const _ of controls)
        received.push(
          ...payloads([decoder.decode((await reader.read()).value)]),
        );
      expect(received).toEqual(controls);
      source.push(frame(controls[2]));
      expect(payloads([decoder.decode((await reader.read()).value)])).toEqual([
        controls[2],
      ]);
      expect(recover).toHaveBeenCalledTimes(1);
      await reader.cancel("resync");
      expect(source.cancelled).toHaveBeenCalledTimes(1);
    },
  );

  it.each(["eof", "read-error", "server-error", "partial-json"])(
    "rejects %s before the boundary without exposing partial runtime output",
    async (failure) => {
      const source = makeSseResponse();
      const reader = wrapReplayFastForward(
        source.response,
        "materialized",
      ).body!.getReader();
      const next = reader.read();
      const rejected = expect(next).rejects.toThrow();
      source.push(frame({ ...header, output: [] }) + frame(reasoning));
      if (failure === "read-error") source.fail(new Error("network gone"));
      else {
        if (failure === "server-error")
          source.push(frame({ error: "prefix read failed" }));
        if (failure === "partial-json") source.push('data: {"object":');
        source.close();
      }
      await rejected;
    },
  );

  it("keeps empty reconnect EOF empty", async () => {
    const source = makeSseResponse();
    const reading = readAllChunks(
      wrapReplayFastForward(source.response, "materialized"),
    );
    source.close();
    expect(await reading).toEqual([]);
  });

  it("cancels a pending prefix and keeps the next stream independent", async () => {
    const old = makeSseResponse();
    const reader = wrapReplayFastForward(
      old.response,
      "materialized",
    ).body!.getReader();
    const pending = reader.read();
    old.push(frame({ ...header, output: [] }) + frame(reasoning));
    await reader.cancel("session changed");
    expect(await pending).toMatchObject({ done: true });
    expect(old.cancelled).toHaveBeenCalledTimes(1);
    const next = makeSseResponse();
    const reading = readAllChunks(
      wrapReplayFastForward(next.response, "materialized"),
    );
    next.push(frame({ ...header, id: "new-run", output: [answer] }) + MARKER);
    next.close();
    expect(payloads(await reading)).toEqual([
      { ...header, id: "new-run", output: [answer] },
    ]);
  });
});
