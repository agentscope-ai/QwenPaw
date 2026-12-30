import { fireEvent, render, screen, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import i18n from "../../../i18n";
import { SteerReceipts } from "./SteerReceipts";

it("keeps even short request diagnostics collapsed and verification available only when idle", () => {
  const diagnostic = "Request timeout: GET /chats/sample/steer";
  const onRefresh = vi.fn();
  const state = {
    receipts: [],
    loading: true,
    submitting: false,
    error: new Error(diagnostic),
  };
  const props = { state, records: [], onRefresh };
  const view = render(<SteerReceipts {...props} />);
  const alert = screen.getByRole("alert");
  const details = within(alert).getByText(i18n.t("chat.composer.stopDetails"));
  const button = screen.getByRole("button", {
    name: i18n.t("chat.checkInstructionStatus"),
  });
  expect(screen.getByText(diagnostic)).not.toBeVisible();
  expect(button).toBeDisabled();
  fireEvent.click(button);
  expect(onRefresh).not.toHaveBeenCalled();
  fireEvent.click(details);
  expect(within(alert).getByRole("region")).toHaveTextContent(diagnostic);
  view.rerender(
    <SteerReceipts {...props} state={{ ...state, loading: false }} />,
  );
  fireEvent.click(button);
  expect(onRefresh).toHaveBeenCalledOnce();
  view.rerender(
    <SteerReceipts
      {...props}
      state={{ ...state, loading: false, error: undefined }}
    />,
  );
  expect(screen.queryByRole("complementary")).toBeNull();
  view.unmount();
});

it("shows one diagnostic for a lost response and keeps a distinct refresh failure visible", () => {
  const receipt = {
    turn_id: "turn",
    client_message_id: "client",
    user_message_id: "",
    content: [{ type: "text", text: "Please continue" }],
    append_seq: 1,
    revision: 0,
    status: "unknown",
    reason: "Error: offline",
  };
  const state = {
    receipts: [receipt],
    pending: { scope: "sample", receipt },
    error: new Error("offline"),
    loading: false,
    submitting: false,
  };
  const props = { state, records: [], onRefresh: vi.fn() };
  const view = render(<SteerReceipts {...props} />);
  expect(screen.getAllByRole("alert")).toHaveLength(1);
  const lostResponse = screen.getByText("Error: offline");
  expect(lostResponse).not.toBeVisible();
  fireEvent.click(lostResponse.closest("details")!.querySelector("summary")!);
  expect(lostResponse).toBeVisible();
  view.rerender(
    <SteerReceipts
      {...props}
      state={{ ...state, error: new Error("refresh failed") }}
    />,
  );
  expect(screen.getAllByRole("alert")).toHaveLength(2);
  const refreshFailure = screen.getByText("refresh failed");
  expect(refreshFailure).not.toBeVisible();
  fireEvent.click(refreshFailure.closest("details")!.querySelector("summary")!);
  expect(refreshFailure).toBeVisible();
  view.unmount();
});
