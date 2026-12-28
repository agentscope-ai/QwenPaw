import { describe, expect, it } from "vitest";
import {
  isModelSlashCommand,
  isMutatingModelSlashCommand,
  isSessionModelChangedFor,
} from "./sessionModelEvents";

const scope = { agentId: "agent", sessionId: "session", chatId: "chat" };

describe("isSessionModelChangedFor", () => {
  it("matches an event for the same agent, session and Chat", () => {
    const event = new CustomEvent("session-model-changed", { detail: scope });

    expect(isSessionModelChangedFor(event, scope)).toBe(true);
  });

  it.each(["agentId", "sessionId", "chatId"])(
    "ignores an event with a different %s",
    (field) => {
      const event = new CustomEvent("session-model-changed", {
        detail: { ...scope, [field]: "other" },
      });

      expect(isSessionModelChangedFor(event, scope)).toBe(false);
    },
  );

  it.each([null, undefined])(
    "normalizes a draft event with chatId=%s",
    (chatId) => {
      const event = new CustomEvent("session-model-changed", {
        detail: { ...scope, chatId },
      });

      expect(isSessionModelChangedFor(event, { ...scope, chatId: null })).toBe(
        true,
      );
      expect(
        isSessionModelChangedFor(event, { ...scope, chatId: undefined }),
      ).toBe(true);
      expect(isSessionModelChangedFor(event, scope)).toBe(false);
    },
  );

  it.each(["legacy", "custom"])("accepts an unscoped %s event", (kind) => {
    const event =
      kind === "legacy"
        ? new Event("session-model-changed")
        : new CustomEvent("session-model-changed");

    expect(isSessionModelChangedFor(event, scope)).toBe(true);
  });
});

describe("isModelSlashCommand", () => {
  it.each([
    "/model",
    "  /MODEL  ",
    "/model reset",
    "/model\treset",
    "/model list",
    "/model openai:gpt-4o",
    "/model help",
    "/model -h",
    "/model --help",
    "/model info",
    "/model info openai:gpt-4o",
  ])("returns true for /model control command %s", (text) => {
    expect(isModelSlashCommand([{ content: [{ type: "text", text }] }])).toBe(
      true,
    );
    expect(isModelSlashCommand([{ content: text }])).toBe(true);
  });

  it.each([
    "/models",
    "/model-foo",
    "hello /model reset",
    "/skills",
    "/clear",
    "",
    "   ",
  ])("returns false for non-model input %s", (text) => {
    expect(isModelSlashCommand([{ content: [{ type: "text", text }] }])).toBe(
      false,
    );
    expect(isModelSlashCommand([{ content: text }])).toBe(false);
  });

  it("returns false for empty, missing, or non-text input", () => {
    expect(isModelSlashCommand(undefined)).toBe(false);
    expect(isModelSlashCommand([])).toBe(false);
    expect(isModelSlashCommand([{}])).toBe(false);
    expect(
      isModelSlashCommand([
        {
          content: [{ type: "image", image_url: "https://example.com/a.png" }],
        },
      ]),
    ).toBe(false);
  });
});

describe("isMutatingModelSlashCommand", () => {
  it.each([
    "/model reset",
    "/model\treset",
    "  /MODEL RESET  ",
    "/model openai:gpt-4o",
    "/model dashscope:qwen-max",
  ])("returns true for mutating command %s", (text) => {
    expect(
      isMutatingModelSlashCommand([{ content: [{ type: "text", text }] }]),
    ).toBe(true);
    expect(isMutatingModelSlashCommand([{ content: text }])).toBe(true);
  });

  it.each([
    "/model",
    "/model   ",
    "/model list",
    "/model help",
    "/model -h",
    "/model --help",
    "/model info",
    "/model info openai:gpt-4o",
    "/model info\topenai:gpt-4o",
    "hello /model reset",
    "/models reset",
    "/skills",
  ])("returns false for read-only or non-model text %s", (text) => {
    expect(
      isMutatingModelSlashCommand([{ content: [{ type: "text", text }] }]),
    ).toBe(false);
  });

  it("returns false for empty or missing input", () => {
    expect(isMutatingModelSlashCommand(undefined)).toBe(false);
    expect(isMutatingModelSlashCommand([])).toBe(false);
    expect(isMutatingModelSlashCommand([{}])).toBe(false);
  });
});
