import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { setShowReplyTimePreference } from "@/utils/chatDisplayPreference";
import type { ReplyTiming } from "../../turnUsage";
import { formatReplyDuration } from "./formatReplyDuration";
import ReplyTime from ".";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, values?: { count?: number }) =>
      values?.count === undefined
        ? key.replace("chat.replyTiming.", "")
        : `${values.count} ${key.replace("chat.replyTiming.", "")}`,
  }),
}));

const timing: ReplyTiming = {
  total_ms: 12_400,
  model_calls: 2,
  tool_calls: 1,
  steps: [
    { kind: "model", name: "qwen", duration_ms: 8100 },
    { kind: "tool", name: "read_file", duration_ms: 41 },
    { kind: "model", name: "qwen", duration_ms: 4200 },
  ],
};

describe("formatReplyDuration", () => {
  it.each([
    [0, "0ms"],
    [999, "999ms"],
    [1000, "1.0s"],
    [12_400, "12.4s"],
    [59_949, "59.9s"],
    [59_960, "1m 00s"],
    [125_000, "2m 05s"],
    [3_600_000, "60m 00s"],
  ])("formats %i ms as %s", (ms, text) => {
    expect(formatReplyDuration(ms)).toBe(text);
  });
});

describe("ReplyTime", () => {
  beforeEach(() => setShowReplyTimePreference(false));

  it("is hidden by default and follows the preference", () => {
    const { container } = render(<ReplyTime timing={timing} />);
    expect(container).toBeEmptyDOMElement();

    act(() => setShowReplyTimePreference(true));
    expect(screen.getByRole("button")).toHaveTextContent(
      "12.4s · 2 modelCalls · 1 toolCalls",
    );
  });

  it("shows nothing for a reply without a measurement", () => {
    setShowReplyTimePreference(true);
    const { container } = render(<ReplyTime />);
    expect(container).toBeEmptyDOMElement();
  });

  it("leaves out call counts of zero", () => {
    setShowReplyTimePreference(true);
    render(<ReplyTime timing={{ ...timing, tool_calls: 0 }} />);
    expect(screen.getByRole("button")).toHaveTextContent(
      /^12\.4s · 2 modelCalls$/,
    );
  });

  it("lists each step on hover and says how many are left out", async () => {
    setShowReplyTimePreference(true);
    render(<ReplyTime timing={{ ...timing, tool_calls: 4 }} />);
    await userEvent.hover(screen.getByRole("button"));

    expect(await screen.findByText("tool: read_file")).toBeInTheDocument();
    expect(screen.getAllByText("model: qwen")).toHaveLength(2);
    expect(screen.getByText("41ms")).toBeInTheDocument();
    expect(screen.getByText("3 omitted")).toBeInTheDocument();
  });
});
