import { describe, expect, it, vi } from "vitest";
import type { ChatSpec } from "../../../api/types/chat";
import { ApiError } from "../../../api/request";
import { createActivityGate } from "../../conversation-host/activityGate";
import { chatApi } from "../../../api/modules/chat";
import { createConversationFork } from "./creation";
import { createConversationDraft } from "./creation";

const chat: ChatSpec = {
  id: "uuid",
  session_id: "runtime",
  user_id: "default",
  channel: "console",
  created_at: null,
  updated_at: null,
};
describe("conversation creation", () => {
  it.each(["gate", "draft"])(
    "shares the first creation with a synchronous %s subscriber",
    async (source) => {
      const create = vi.fn().mockResolvedValue(chat);
      const gate = createActivityGate();
      const draft = createConversationDraft("A", create, gate);
      let nested: Promise<ChatSpec> | undefined;
      const unsubscribe = (source === "gate" ? gate : draft).subscribe(() => {
        unsubscribe();
        nested = draft.ensure("second");
      });
      const first = draft.ensure("first");
      await Promise.all([first, nested]);
      expect(nested).toBe(first);
      expect(create).toHaveBeenCalledOnce();
      expect(create.mock.calls[0][0].name).toBe("first");
      expect(gate.getAgentOperations("A")).toEqual([]);
    },
  );

  it.each(["gate", "draft"])(
    "does not create after disposal from the %s notification",
    async (source) => {
      const create = vi.fn().mockResolvedValue(chat);
      const gate = createActivityGate();
      const draft = createConversationDraft("A", create, gate);
      const unsubscribe = (source === "gate" ? gate : draft).subscribe(() => {
        unsubscribe();
        draft.dispose();
      });
      await expect(draft.ensure("first")).rejects.toMatchObject({
        name: "AbortError",
      });
      expect(create).not.toHaveBeenCalled();
      expect(gate.getAgentOperations("A")).toEqual([]);
    },
  );
  it("shares one creation and publishes only the confirmed backend chat identity", async () => {
    let resolve!: (chat: ChatSpec) => void;
    const create = vi.fn().mockReturnValue(
      new Promise<ChatSpec>((done) => {
        resolve = done;
      }),
    );
    const gate = createActivityGate();
    const draft = createConversationDraft("A", create, gate);
    const first = draft.ensure("question");
    const second = draft.ensure("other");
    expect(first).toBe(second);
    expect(gate.tryFreeze({ agentId: "A", chatId: "" })).toBeNull();
    expect(create.mock.calls[0][1].agentId).toBe("A");
    resolve(chat);
    expect(await first).toEqual(chat);
    expect(await draft.ensure("again")).toEqual(chat);
    expect(create).toHaveBeenCalledTimes(1);
    expect(gate.getOperations({ agentId: "A", chatId: "" })).toEqual([]);
  });

  it.each([
    { id: 1 },
    { session_id: "  " },
    { session_id: 42 },
    { user_id: null },
    { channel: undefined },
  ])("does not retry an invalid chat identity (%j)", async (patch) => {
    const create = vi.fn().mockResolvedValue({ ...chat, ...patch });
    const draft = createConversationDraft("A", create, createActivityGate());
    await expect(draft.ensure("question")).rejects.toThrow();
    expect(draft.getSnapshot().outcome).toBe("unknown");
    await expect(draft.ensure("again")).rejects.toThrow();
    expect(create).toHaveBeenCalledOnce();
  });

  it("does not automatically create again after an unknown network outcome", async () => {
    const create = vi.fn().mockRejectedValue(new TypeError("lost"));
    const draft = createConversationDraft("A", create, createActivityGate());
    await expect(draft.ensure("first")).rejects.toThrow("lost");
    await expect(draft.ensure("second")).rejects.toThrow("lost");
    expect(draft.getSnapshot().outcome).toBe("unknown");
    expect(create).toHaveBeenCalledTimes(1);
  });

  it("allows retry after a definite rejection, including synchronous transport failures", async () => {
    const create = vi
      .fn()
      .mockImplementationOnce(() => {
        throw new ApiError(400, "bad request");
      })
      .mockResolvedValueOnce(chat);
    const draft = createConversationDraft("A", create, createActivityGate());
    await expect(draft.ensure("first")).rejects.toThrow("bad request");
    expect(draft.getSnapshot().outcome).toBe("rejected");
    expect(await draft.ensure("second")).toEqual(chat);
  });

  it("does not publish a late creation after the composer is disposed", async () => {
    let resolve!: (chat: ChatSpec) => void;
    const create = vi.fn().mockReturnValue(
      new Promise<ChatSpec>((done) => {
        resolve = done;
      }),
    );
    const draft = createConversationDraft("A", create, createActivityGate());
    const pending = draft.ensure("question");
    draft.dispose();
    expect(create.mock.calls[0][1].signal.aborted).toBe(true);
    resolve(chat);
    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
    expect(draft.getSnapshot().outcome).not.toBe("confirmed");
  });
});

describe("reply fork creation", () => {
  const scope = { agentId: "A", chatId: "canonical-chat" };
  it("allows fresh creation and fork attempts after a version switch is canceled", async () => {
    const gate = createActivityGate();
    const permit = gate.tryFreeze(scope)!;
    const create = vi.fn().mockResolvedValue(chat);
    const draft = createConversationDraft("A", create, gate);
    const api = {
      ...chatApi,
      forkCapability: vi.fn().mockResolvedValue({ can_fork: true }),
      forkChat: vi.fn().mockResolvedValue(chat),
    };
    const fork = createConversationFork(scope, api, gate);
    await expect(draft.ensure("blocked")).rejects.toMatchObject({
      name: "AbortError",
    });
    await expect(fork.create("turn")).rejects.toMatchObject({
      name: "AbortError",
    });
    expect(draft.getSnapshot().outcome).toBe("idle");
    expect(create).not.toHaveBeenCalled();
    expect(api.forkCapability).not.toHaveBeenCalled();
    expect(api.forkChat).not.toHaveBeenCalled();
    permit.release();
    await expect(draft.ensure("retry")).resolves.toEqual(chat);
    await expect(fork.create("turn")).resolves.toEqual(chat);
    expect(gate.getAgentOperations("A")).toEqual([]);
  });
  it("does not allow a second fork during synchronous gate notification", async () => {
    const gate = createActivityGate();
    const api = {
      ...chatApi,
      forkCapability: vi.fn().mockResolvedValue({ can_fork: true }),
      forkChat: vi.fn().mockResolvedValue(chat),
    };
    const fork = createConversationFork(scope, api, gate);
    let nested!: Promise<ChatSpec>;
    const unsubscribe = gate.subscribe(() => {
      unsubscribe();
      nested = fork.create("turn");
    });
    const first = fork.create("turn");
    const results = await Promise.allSettled([first, nested]);
    expect(results.map((result) => result.status)).toEqual([
      "fulfilled",
      "rejected",
    ]);
    expect(api.forkChat).toHaveBeenCalledOnce();
    expect(gate.getAgentOperations("A")).toEqual([]);
  });

  it("can check a fork without AbortSignal.any and releases the trigger listener", async () => {
    const api = {
      ...chatApi,
      forkCapability: vi.fn().mockResolvedValue({ can_fork: true }),
    };
    const fork = createConversationFork(scope, api, createActivityGate());
    const button = new AbortController();
    const original = Object.getOwnPropertyDescriptor(AbortSignal, "any");
    try {
      Object.defineProperty(AbortSignal, "any", {
        configurable: true,
        value: undefined,
      });
      await fork.check("turn", button.signal);
      button.abort();
      expect(api.forkCapability.mock.calls[0][3].aborted).toBe(false);
    } finally {
      if (original) Object.defineProperty(AbortSignal, "any", original);
      else Reflect.deleteProperty(AbortSignal, "any");
      fork.dispose();
    }
  });
  it("cancels only the withdrawn check and aborts outstanding reads on disposal", async () => {
    let release!: () => void;
    const pending = new Promise((resolve) => {
      release = () => resolve({ can_fork: true });
    });
    const api = {
      ...chatApi,
      forkCapability: vi.fn().mockReturnValue(pending),
    };
    const fork = createConversationFork(scope, api, createActivityGate());
    const button = new AbortController();
    const first = fork.check("first", button.signal);
    const second = fork.check("second");
    const [a, b] = api.forkCapability.mock.calls;
    button.abort();
    expect(a[3]?.aborted).toBe(true);
    expect(b[3]?.aborted).toBe(false);
    fork.dispose();
    expect(b[3].aborted).toBe(true);
    release();
    await expect(first).rejects.toMatchObject({ name: "AbortError" });
    await expect(second).rejects.toMatchObject({ name: "AbortError" });
  });
  it("rechecks ownership between successful capability resolution and POST", async () => {
    const api = {
      ...chatApi,
      forkCapability: vi.fn().mockResolvedValue({ can_fork: true }),
      forkChat: vi.fn().mockResolvedValue(chat),
    };
    const gate = createActivityGate();
    const fork = createConversationFork(scope, api, gate);
    const pending = fork.create("turn");
    queueMicrotask(() => fork.dispose());
    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
    expect(api.forkChat).not.toHaveBeenCalled();
    expect(gate.getOperations(scope)).toEqual([]);
  });
  it.each(["false", 1, {}])(
    "requires an explicit boolean fork capability (%j)",
    async (can_fork) => {
      const api = {
        ...chatApi,
        forkCapability: vi.fn().mockResolvedValue({ can_fork }),
        forkChat: vi.fn().mockResolvedValue(chat),
      };
      const fork = createConversationFork(scope, api, createActivityGate());
      await expect(fork.create("turn")).rejects.toThrow();
      expect(api.forkChat).not.toHaveBeenCalled();
      api.forkCapability.mockResolvedValue({ can_fork: true });
      await expect(fork.create("turn")).resolves.toEqual(chat);
    },
  );
  it.each([{ id: scope.chatId }, { session_id: "   " }])(
    "does not adopt or repeat an invalid fork identity (%j)",
    async (patch) => {
      const api = {
        ...chatApi,
        forkCapability: vi.fn().mockResolvedValue({ can_fork: true }),
        forkChat: vi.fn().mockResolvedValue({ ...chat, ...patch }),
      };
      const fork = createConversationFork(scope, api, createActivityGate());
      for (let attempt = 0; attempt < 2; attempt++) {
        await expect(fork.create("turn")).rejects.toMatchObject({
          code: "fork_result_unknown",
        });
        expect(api.forkChat).toHaveBeenCalledOnce();
      }
    },
  );
  it("captures scope, revalidates and holds the gate until creation settles", async () => {
    let resolve!: (value: ChatSpec) => void;
    const api = {
      ...chatApi,
      forkCapability: vi.fn().mockResolvedValue({ can_fork: true }),
      forkChat: vi.fn().mockReturnValue(
        new Promise<ChatSpec>((done) => {
          resolve = done;
        }),
      ),
    };
    const gate = createActivityGate();
    const fork = createConversationFork(scope, api, gate);
    await fork.check("turn");
    const request = fork.create("turn");
    await vi.waitFor(() => expect(api.forkChat).toHaveBeenCalled());
    expect(api.forkCapability).toHaveBeenCalledTimes(2);
    expect(api.forkChat).toHaveBeenCalledWith("canonical-chat", "turn", "A");
    expect(gate.tryFreeze(scope)).toBeNull();
    await expect(fork.create("other")).rejects.toThrow("already");
    resolve(chat);
    expect(await request).toEqual(chat);
    expect(await fork.create("turn")).toEqual(chat);
    expect(api.forkChat).toHaveBeenCalledTimes(1);
    expect(gate.getOperations(scope)).toEqual([]);
  });
  it("retries a failed capability read but never repeats an uncertain POST", async () => {
    const api = {
      ...chatApi,
      forkCapability: vi
        .fn()
        .mockRejectedValueOnce(new Error("offline"))
        .mockResolvedValue({ can_fork: true }),
      forkChat: vi.fn().mockRejectedValue(new TypeError("lost reply")),
    };
    const fork = createConversationFork(scope, api, createActivityGate());
    await expect(fork.create("turn")).rejects.toThrow("offline");
    expect(api.forkChat).not.toHaveBeenCalled();
    await expect(fork.create("turn")).rejects.toMatchObject({
      code: "fork_result_unknown",
    });
    await expect(fork.create("turn")).rejects.toMatchObject({
      code: "fork_result_unknown",
    });
    await expect(fork.check("turn")).rejects.toMatchObject({
      code: "fork_result_unknown",
    });
    expect(api.forkCapability).toHaveBeenCalledTimes(2);
    await expect(fork.check("other")).resolves.toBeUndefined();
    expect(api.forkChat).toHaveBeenCalledTimes(1);
  });
  it("suppresses both post-disposal dispatch and late creation delivery", async () => {
    let resolve!: (value: { can_fork: boolean; reason: null }) => void;
    const api = {
      ...chatApi,
      forkCapability: vi.fn().mockReturnValue(
        new Promise((done) => {
          resolve = done;
        }),
      ),
      forkChat: vi.fn().mockResolvedValue(chat),
    };
    const gate = createActivityGate();
    const fork = createConversationFork(scope, api, gate);
    const pending = fork.create("turn");
    fork.dispose();
    resolve({ can_fork: true, reason: null });
    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
    expect(api.forkChat).not.toHaveBeenCalled();
    expect(gate.getOperations(scope)).toEqual([]);
    let created!: (value: ChatSpec) => void;
    api.forkCapability.mockResolvedValue({ can_fork: true, reason: null });
    api.forkChat.mockReturnValue(
      new Promise((done) => {
        created = done;
      }),
    );
    const late = createConversationFork(scope, api, gate);
    const result = late.create("turn");
    await vi.waitFor(() => expect(api.forkChat).toHaveBeenCalled());
    late.dispose();
    created(chat);
    await expect(result).rejects.toMatchObject({ name: "AbortError" });
    expect(gate.getOperations(scope)).toEqual([]);
  });
});
