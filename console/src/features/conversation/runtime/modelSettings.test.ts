import { describe, expect, it, vi } from "vitest";
import { createModelSettings } from "./modelSettings";
import { createActivityGate } from "../../conversation-host/activityGate";
import { createExecutionRuntime } from "./execution";
import { readPendingThinking } from "../../thinking/sessionThinkingApi";
import type { ThinkingView } from "../../thinking/types";

const view: ThinkingView = {
  provider_id: "provider",
  model: "model",
  model_key: "provider:model",
  value: { level: "inherit" },
  effective: { level: "high" },
  source: "agent",
  reason: null,
  control: { kind: "effort", efforts: ["low", "high"], supports_off: true },
};
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

describe("scoped model settings", () => {
  it.each(["gate", "owner"])(
    "cancels a write on synchronous departure from %s notification",
    async (source) => {
      const gate = createActivityGate();
      const saveModel = vi.fn();
      const model = createModelSettings(
        { agentId: "A", settingsId: "chat", chatId: "chat" },
        { gate, saveModel },
      );
      const stop = (source === "gate" ? gate : model).subscribe(() =>
        model.dispose(),
      );
      expect(await model.selectModel({ provider_id: "p", model: "new" })).toBe(
        false,
      );
      expect(saveModel).not.toHaveBeenCalled();
      expect(gate.getAgentOperations("A")).toEqual([]);
      stop();
    },
  );

  it.each([
    { control: null },
    { control: { ...view.control, efforts: "high" } },
    { value: null },
    { model_name: {} },
    { effective: { level: {} } },
  ])(
    "keeps the last valid model on incomplete confirmation %j",
    async (patch) => {
      const load = vi
        .fn()
        .mockResolvedValueOnce(view)
        .mockResolvedValueOnce({ ...view, ...patch })
        .mockResolvedValueOnce(view);
      const saveModel = vi.fn();
      const saveThinking = vi.fn();
      const gate = createActivityGate();
      const model = createModelSettings(
        { agentId: "A", settingsId: "chat", chatId: "chat" },
        { gate, load, saveModel, saveThinking },
      );
      await model.refresh();
      expect(await model.selectModel({ provider_id: "p", model: "new" })).toBe(
        false,
      );
      expect(model.getSnapshot().view).toEqual(view);
      expect(model.getSnapshot().error).toBeTruthy();
      expect(await model.saveThinking({ level: "low" })).toBe(false);
      expect(saveThinking).not.toHaveBeenCalled();
      expect(gate.getAgentOperations("A")).toEqual([]);
      await model.refresh();
      expect(model.getSnapshot().error).toBeUndefined();
      expect(saveModel).toHaveBeenCalledOnce();
      model.dispose();
    },
  );

  it("holds admission during a scoped write and prevents sending until it settles", async () => {
    const gate = createActivityGate();
    const pending = deferred<{
      active_llm: null;
      effective_max_input_length: null;
    }>();
    const saveModel = vi.fn().mockReturnValue(pending.promise);
    const load = vi.fn().mockResolvedValue(view);
    const model = createModelSettings(
      { agentId: "A", settingsId: "view", chatId: "chat" },
      { gate, load, saveModel },
    );
    const transport = {
      send: vi.fn(),
      resume: vi.fn(),
      stop: vi.fn(),
      status: vi.fn(),
    };
    const execution = createExecutionRuntime(
      {
        agentId: "A",
        chatId: "chat",
        runtimeSessionId: "runtime",
        userId: "user",
        channel: "console",
      },
      transport,
      async () => "terminal",
      gate,
    );
    const selected = { provider_id: "provider", model: "next" };
    const saving = model.selectModel(selected);
    selected.model = "later";
    expect(saveModel).toHaveBeenCalledWith(
      "A",
      { sessionId: "view", chatId: "chat" },
      { provider_id: "provider", model: "next" },
    );
    expect(gate.tryFreeze({ agentId: "A", chatId: "chat" })).toBeNull();
    expect(
      await execution.submit({ input: [{ role: "user", content: [] }] }),
    ).toBe(false);
    expect(transport.send).not.toHaveBeenCalled();
    expect(await model.reset()).toBe(false);
    pending.resolve({ active_llm: null, effective_max_input_length: null });
    expect(await saving).toBe(true);
    expect(gate.getOperations({ agentId: "A", chatId: "chat" })).toEqual([]);
    model.dispose();
    execution.dispose();
  });

  it("does not let an old refresh overwrite a model write and suppresses late disposed results", async () => {
    const old = deferred<ThinkingView>();
    const load = vi
      .fn()
      .mockReturnValueOnce(old.promise)
      .mockResolvedValue({ ...view, model: "next" });
    const model = createModelSettings(
      { agentId: "A", settingsId: "view", chatId: "chat" },
      {
        load,
        saveModel: vi.fn().mockResolvedValue({ active_llm: null }),
        gate: createActivityGate(),
      },
    );
    const refreshing = model.refresh();
    await model.selectModel({ provider_id: "provider", model: "next" });
    old.resolve(view);
    await refreshing;
    expect(model.getSnapshot().view?.model).toBe("next");
    const late = deferred<ThinkingView>();
    load.mockReturnValueOnce(late.promise);
    const pending = model.refresh();
    const listener = vi.fn();
    model.subscribe(listener);
    model.dispose();
    late.resolve(view);
    await pending;
    expect(listener).not.toHaveBeenCalled();
  });

  it("keeps a new draft's thinking setting local and uses the explicit chat for persisted writes", async () => {
    sessionStorage.clear();
    const saveThinking = vi.fn().mockResolvedValue(view);
    const draft = createModelSettings(
      { agentId: "A", settingsId: "draft" },
      {
        load: vi.fn().mockResolvedValue(view),
        saveThinking,
        gate: createActivityGate(),
      },
    );
    await draft.refresh();
    await draft.saveThinking({ level: "low" });
    expect(saveThinking).not.toHaveBeenCalled();
    expect(readPendingThinking("A", "draft", "provider:model")).toEqual({
      level: "low",
    });
    expect(readPendingThinking("B", "draft", "provider:model")).toBeNull();
    draft.dispose();
    const persisted = createModelSettings(
      { agentId: "B", settingsId: "other", chatId: "canonical" },
      {
        load: vi.fn().mockResolvedValue(view),
        saveThinking,
        gate: createActivityGate(),
      },
    );
    await persisted.refresh();
    await persisted.saveThinking({ level: "high" });
    expect(saveThinking).toHaveBeenCalledWith(
      "B",
      "canonical",
      { level: "high" },
      "provider:model",
    );
    persisted.dispose();
  });
});

describe("returning to a chat during a settings change", () => {
  const scope = { agentId: "A", chatId: "chat", settingsId: "view" };
  it.each([true, false])(
    "reads once after the previous save settles (success=%s)",
    async (success) => {
      const gate = createActivityGate();
      const pending = deferred<void>();
      const saveModel = vi.fn(async () => {
        await pending.promise;
        if (!success) throw new Error("response lost");
        return { active_llm: null, effective_max_input_length: null };
      });
      const first = createModelSettings(scope, { gate, saveModel });
      const saving = first.selectModel({
        provider_id: "provider",
        model: "next",
      });
      first.dispose();
      const load = vi.fn().mockResolvedValue({ ...view, model: "confirmed" });
      const next = createModelSettings(scope, { gate, load, saveModel });
      const refreshing = next.refresh();
      expect(load).not.toHaveBeenCalled();
      expect(next.getSnapshot().loading).toBe(true);
      expect(await next.reset()).toBe(false);
      const other = createModelSettings(
        { ...scope, chatId: "other" },
        { gate, load: vi.fn().mockResolvedValue(view) },
      );
      await other.refresh();
      expect(other.getSnapshot().view).toEqual(view);
      other.dispose();
      pending.resolve();
      expect(await saving).toBe(success);
      await refreshing;
      expect(next.getSnapshot().view?.model).toBe("confirmed");
      expect(load).toHaveBeenCalledOnce();
      expect(saveModel).toHaveBeenCalledOnce();
      next.dispose();
    },
  );
  it("coalesces repeat refreshes and cancels the wait on departure", async () => {
    const gate = createActivityGate();
    const lease = gate.begin(scope, "settings")!;
    const load = vi.fn().mockResolvedValue(view);
    const next = createModelSettings(scope, { gate, load });
    const first = next.refresh();
    const second = next.refresh();
    next.dispose();
    await Promise.all([first, second]);
    lease.release();
    expect(load).not.toHaveBeenCalled();
  });

  it("allows a read-only retry after a failed confirmation", async () => {
    const gate = createActivityGate();
    const lease = gate.begin(scope, "settings")!;
    const error = new Error("offline");
    const load = vi
      .fn()
      .mockRejectedValueOnce(error)
      .mockResolvedValueOnce(view);
    const saveModel = vi.fn();
    const next = createModelSettings(scope, { gate, load, saveModel });
    const confirming = next.refresh();
    lease.release();
    await confirming;
    expect(next.getSnapshot()).toMatchObject({
      loading: false,
      saving: false,
      error,
    });
    await next.refresh();
    expect(next.getSnapshot()).toMatchObject({
      loading: false,
      saving: false,
      view,
      error: undefined,
    });
    expect(load).toHaveBeenCalledTimes(2);
    expect(saveModel).not.toHaveBeenCalled();
    next.dispose();
  });
});
