import { afterEach, expect, it, vi } from "vitest";
import { chatApi } from "../../../api/modules/chat";
import { executionTransport } from "./execution";

afterEach(() => vi.restoreAllMocks());

it("keeps runtime tuple routing separate from chat identity and freezes route fields after payload transforms", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response());
  const session = {
    agentId: "agent",
    chatId: "uuid",
    runtimeSessionId: "shared-runtime",
    userId: "user",
    channel: "console",
  };
  const signal = new AbortController().signal;
  const input = [
    {
      role: "user",
      content: [
        {
          type: "text",
          text: 'C:\\work folder\\app.ts:7-9\n@ "/missing/unfinished path',
        },
      ],
    },
  ];
  await executionTransport.send(
    session,
    {
      input,
      session_id: "wrong",
      user_id: "wrong-user",
      channel: "wrong-channel",
      stream: false,
      reconnect: true,
    },
    signal,
  );
  const request = fetch.mock.calls[0][1]!;
  expect(JSON.parse(String(request.body))).toMatchObject({
    input,
    session_id: "shared-runtime",
    user_id: "user",
    channel: "console",
    stream: true,
    reconnect: false,
  });
  expect(new Headers(request.headers).get("X-Agent-Id")).toBe("agent");
  expect(request.signal).toBe(signal);
  await executionTransport.resume(session, signal);
  expect(String(fetch.mock.calls[1][0])).toContain(
    "/console/chat?materialized_replay=1",
  );
  expect(JSON.parse(String(fetch.mock.calls[1][1]?.body))).toMatchObject({
    session_id: "shared-runtime",
    reconnect: true,
  });
  const stop = vi
    .spyOn(chatApi, "stopChat")
    .mockResolvedValue({ stopped: true });
  const status = vi
    .spyOn(chatApi, "getChatStatus")
    .mockResolvedValue({ status: "idle" });
  const other = { ...session, chatId: "another-uuid" };
  expect(await executionTransport.stop(session)).toEqual({ stopped: false });
  await executionTransport.stop(session, "run");
  await executionTransport.stop(other, undefined, "client");
  await executionTransport.status(session, signal);
  await executionTransport.status(other, signal);
  expect(stop.mock.calls).toEqual([
    ["uuid", "agent", "run"],
    ["another-uuid", "agent", undefined, "client"],
  ]);
  expect(status.mock.calls).toEqual([
    ["uuid", { agentId: "agent", signal }],
    ["another-uuid", { agentId: "agent", signal }],
  ]);
});
