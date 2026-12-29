import { afterEach, expect, it, vi } from "vitest";
import { chatApi } from "../../../api/modules/chat";
import { steerTransport } from "./steer";
afterEach(() => vi.restoreAllMocks());
const scope = { agentId: "a", chatId: "c" };
const input = {
  turn_id: "r",
  client_message_id: "m",
  content: [{ type: "text" as const, text: "next" }],
};
it.each(["AUTO", "STRICT", undefined])(
  "preserves approval %s on automatic admission",
  async (approvalLevel) => {
    const post = vi
      .spyOn(chatApi, "submitChatInput")
      .mockResolvedValue({ disposition: "followup_queued", status: "pending" });
    const signal = new AbortController().signal;
    const receipt = await steerTransport.submit(
      scope,
      { ...input, intent: "auto", approvalLevel },
      signal,
    );
    expect(post).toHaveBeenCalledWith("c", "m", input.content, "a", {
      intent: "auto",
      duringRunId: "r",
      approvalLevel,
      signal,
    });
    expect(receipt).toMatchObject({
      disposition: "followup_queued",
      client_message_id: "m",
    });
  },
);
it("keeps an unconfirmed admission unknown until lookup settles it", async () => {
  const signal = new AbortController().signal;
  const post = vi
    .spyOn(chatApi, "submitChatInput")
    .mockRejectedValue(new Error("lost response"));
  await expect(
    steerTransport.submit(scope, { ...input, intent: "auto" }, signal),
  ).rejects.toThrow("lost response");
  const receipt = {
    ...input,
    status: "unknown" as const,
    revision: 0,
    append_seq: 0,
    user_message_id: "",
  };
  const lookup = vi
    .spyOn(chatApi, "getInputReceipts")
    .mockResolvedValue([{ disposition: "followup_queued", status: "pending" }]);
  expect(post).toHaveBeenCalledOnce();
  expect(await steerTransport.receipt!(scope, receipt, signal)).toMatchObject({
    disposition: "followup_queued",
    client_message_id: "m",
  });
  expect(lookup).toHaveBeenCalledWith("c", ["m"], "a", signal);
});
it("rejects a different run for explicit steering", async () => {
  const post = vi.spyOn(chatApi, "submitChatInput").mockResolvedValue({
    disposition: "steer_accepted",
    status: "claimed",
    run_id: "other",
  });
  const receipt = await steerTransport.submit(
    scope,
    input,
    new AbortController().signal,
  );
  expect(post.mock.calls[0][4]).toMatchObject({
    intent: "steer",
    duringRunId: "r",
  });
  expect(receipt.status).toBe("failed");
});
