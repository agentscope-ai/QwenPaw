import { fireEvent, render, screen, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import i18n from "../../../i18n";
import { SteerReceipts } from "./SteerReceipts";

it("keeps long diagnostics expandable and verification available only when idle", () => {
  const diagnostic = "request_id_".repeat(40);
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
    name: i18n.t("chat.steer.verify"),
  });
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
  expect(screen.getByRole("alert")).toHaveTextContent("offline");
  view.rerender(
    <SteerReceipts
      {...props}
      state={{ ...state, error: new Error("refresh failed") }}
    />,
  );
  expect(screen.getAllByRole("alert")).toHaveLength(2);
  expect(screen.getByText("refresh failed")).toBeVisible();
  view.unmount();
});
