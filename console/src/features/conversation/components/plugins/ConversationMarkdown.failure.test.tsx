import { render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import {
  ConversationMarkdown,
  ConversationReadonlyMarkdown,
} from "./ConversationMarkdown";

const failedImport = vi.hoisted(() => vi.fn());
vi.mock("./ConversationRichMarkdown", () => {
  failedImport();
  throw new Error("Rich renderer unavailable");
});

it("keeps escaped message text readable and updatable when the rich renderer fails", async () => {
  const scope = {
    agentId: "agent",
    chatId: "chat",
    messageId: "message",
    contentIndex: 0,
    isStreaming: true,
  };
  const view = render(
    <>
      <ConversationMarkdown {...scope}>
        {"History\n<script>alert(1)</script>"}
      </ConversationMarkdown>
      <ConversationReadonlyMarkdown>
        {"Read-only history"}
      </ConversationReadonlyMarkdown>
    </>,
  );
  await waitFor(() => expect(failedImport).toHaveBeenCalledOnce());
  expect(screen.getByText(/History/)).toHaveTextContent(
    "<script>alert(1)</script>",
  );
  expect(screen.getByText("Read-only history")).toBeInTheDocument();
  expect(view.container.querySelector("script")).toBeNull();
  view.rerender(
    <>
      <ConversationMarkdown {...scope}>
        {"Updated history"}
      </ConversationMarkdown>
      <ConversationReadonlyMarkdown>
        {"Updated read-only history"}
      </ConversationReadonlyMarkdown>
    </>,
  );
  expect(await screen.findByText("Updated history")).toBeInTheDocument();
  expect(screen.getByText("Updated read-only history")).toBeInTheDocument();
});
