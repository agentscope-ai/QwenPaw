import { render, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { ConversationReadonlyMarkdown } from "./ConversationRichMarkdown";

const failed = vi.hoisted(() => vi.fn());
vi.mock(
  "../../../../components/RenderableCodeBlock/RenderableCodeBlock",
  () => {
    failed();
    throw new Error("highlighting unavailable");
  },
);

it("keeps long source lines horizontally scrollable if highlighting fails", async () => {
  const line = "x".repeat(250);
  const view = render(
    <ConversationReadonlyMarkdown>{`~~~ts\n${line}\nlast\n~~~`}</ConversationReadonlyMarkdown>,
  );
  await waitFor(() => expect(failed).toHaveBeenCalled());
  const pre = view.container.querySelector("section.qwenpaw-code-block pre");
  expect(pre?.textContent).toBe(`${line}\nlast`);
  expect(pre).toHaveStyle({ whiteSpace: "pre", overflowX: "auto" });
});
