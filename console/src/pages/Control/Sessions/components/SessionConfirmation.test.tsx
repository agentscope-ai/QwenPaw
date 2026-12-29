// @vitest-environment jsdom
import { cleanup, render } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, it, expect, vi } from "vitest";
import { SessionConfirmation } from "./SessionConfirmation";
import type { Session } from "./constants";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, opts?: { count: number }) =>
      opts?.count ? key + " " + opts.count : key,
  }),
}));
vi.mock("@/components/interaction/ActionConfirmation", () => ({
  ActionConfirmation: ({ children }: { children: ReactNode }) => (
    <div>{children}</div>
  ),
}));
afterEach(cleanup);
const a: Session = {
  id: "r1",
  name: "Weekly",
  user_id: "Ada",
  session_id: "s1",
  archived: true,
  channel: "console",
  created_at: null,
  updated_at: null,
};
const b = { ...a, id: "r2", user_id: "Bo", session_id: "s2" };
function review(ids: string[], results: Session[]) {
  return render(
    <SessionConfirmation
      owner="Agent"
      rows={[a, b]}
      results={results}
      hints={
        new Map([
          ["r1", "Ada"],
          ["r2", "Bo"],
        ])
      }
      decision={{ operation: "delete", ids, batch: true }}
      busy={false}
      failed={false}
      close={vi.fn()}
      confirm={vi.fn()}
    />,
  );
}
it("identifies the only target outside an empty result without expansion", () => {
  const { container, getByText } = review(["r1"], []);
  expect(container.querySelector("details")).toBeNull();
  getByText("sessions.hidden 1");
  getByText("Weekly");
  getByText("channels.channelNames.console · Ada");
  expect(container.textContent).not.toContain("Bo");
});
it("separates matching and hidden records for a mixed selection", () => {
  const { container, getByText } = review(["r1", "r2"], [b]);
  getByText("sessions.review 2");
  getByText("sessions.matched 1");
  getByText("sessions.outside 1");
  const items = container.querySelectorAll("details li");
  expect(items).toHaveLength(2);
  expect(items[0].textContent).toContain("Bo · s2 · r2");
  expect(items[1].textContent).toContain("Ada · s1 · r1");
});
