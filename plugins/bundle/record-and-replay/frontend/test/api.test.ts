import { describe, it, expect, vi } from "vitest";
import { createRecordingApi } from "../src/api";

const mocks = vi.hoisted(() => ({ fetch: vi.fn() }));
vi.mock("../src/host", () => ({ host: mocks }));

describe("recording API workspace binding", () => {
  it("keeps an existing Learn request on its captured agent", async () => {
    mocks.fetch.mockResolvedValue({ ok: true, json: async () => ({}) });
    const original = createRecordingApi("agent-a");
    const later = createRecordingApi("agent-b");
    await later.getStatus();
    await original.generateDraft("consent-a");
    expect(mocks.fetch.mock.calls[0][0]).toBe(
      "/record-and-replay/status?agent_id=agent-b",
    );
    expect(mocks.fetch.mock.calls[1][0]).toBe(
      "/record-and-replay/learn/generate?agent_id=agent-a",
    );
  });
  it("saves the approved content to the captured workspace before clearing its draft", async () => {
    const ok = (body: unknown) => ({ ok: true, json: async () => body });
    mocks.fetch
      .mockReset()
      .mockResolvedValueOnce(ok({ name: "demo", content: "approved" }))
      .mockResolvedValueOnce(ok({ name: "demo", created: true }))
      .mockResolvedValueOnce(ok({ ok: true }));
    await createRecordingApi("agent-a").materializeSkill({
      draft_id: "draft",
      name: "demo",
      content: "edited",
    });
    expect(mocks.fetch.mock.calls.map(([path]) => path)).toEqual([
      "/record-and-replay/learn/approve?agent_id=agent-a",
      "/skills",
      "/record-and-replay/learn/draft/draft?agent_id=agent-a",
    ]);
    const init = mocks.fetch.mock.calls[1][1];
    expect(init.headers["X-Agent-Id"]).toBe("agent-a");
    expect(JSON.parse(init.body)).toEqual({
      name: "demo",
      content: "approved",
      enable: true,
    });
  });
  it("keeps the draft when the workspace rejects the Skill", async () => {
    mocks.fetch
      .mockReset()
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ name: "demo", content: "approved" }),
      })
      .mockResolvedValueOnce({
        ok: false,
        status: 409,
        json: async () => ({ detail: "skill already exists" }),
      });
    await expect(
      createRecordingApi("agent-a").materializeSkill({
        draft_id: "draft",
        name: "demo",
        content: "edited",
      }),
    ).rejects.toThrow("skill already exists");
    expect(mocks.fetch.mock.calls.map(([path]) => path)).toEqual([
      "/record-and-replay/learn/approve?agent_id=agent-a",
      "/skills",
    ]);
  });
  it("does not retry an uncertain mutation", async () => {
    mocks.fetch.mockReset().mockRejectedValue(new Error("connection lost"));
    await expect(createRecordingApi("agent-a").start()).rejects.toThrow(
      "connection lost",
    );
    expect(mocks.fetch).toHaveBeenCalledTimes(1);
  });
});
