/**
 * BroadcastModal.test.tsx — cancel must stay reachable during a download.
 *
 * Regression: antd 5.29 short-circuits `onCancel` whenever `confirmLoading`
 * is set (`modal/Modal.js`), so binding the busy state to that prop turned
 * "Cancel import" into a button that looked enabled and did nothing.
 *
 * This drives the real modal footer: start a download whose promise stays
 * pending, then click the cancel button and expect the job canceller to be
 * reached. With the old `confirmLoading` binding the click never arrives.
 */
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type {
  PoolSkillSpec,
  WorkspaceSkillSummary,
} from "../../../../api/types";
import { pairKey, unconfirmedDeliveries } from "../broadcastPlan";
import { BroadcastModal } from "./BroadcastModal";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, options?: { count: number }) =>
      key === "skills.unchangedCount" ? `${key} (${options?.count})` : key,
  }),
}));

vi.mock("@number-flow/react", () => ({ default: () => null }));

// The design package resolves its antd re-exports differently under Vitest.
vi.mock("@agentscope-ai/design", () => ({
  Button: ({
    children,
    onClick,
    disabled,
    ...rest
  }: {
    children?: React.ReactNode;
    onClick?: () => void;
    disabled?: boolean;
  }) => (
    <button type="button" onClick={onClick} disabled={disabled} {...rest}>
      {children}
    </button>
  ),
  Input: () => null,
  Select: () => null,
  Tooltip: ({ children }: { children?: React.ReactNode }) => <>{children}</>,
}));

const SKILLS: PoolSkillSpec[] = [
  { name: "demo-skill", source: "external", tags: [] },
];

const WORKSPACES: WorkspaceSkillSummary[] = [
  { agent_id: "ws-a", agent_name: "Workspace A", skill_names: [] },
];

describe("BroadcastModal cancel handling", () => {
  it("reviews preselected skills before expanding the catalog and preserves the target", async () => {
    const user = userEvent.setup();
    const confirm = vi.fn().mockResolvedValue(undefined);
    render(
      <BroadcastModal
        open
        skills={[...SKILLS, { name: "second", source: "builtin" }]}
        workspaces={WORKSPACES}
        initialSkillNames={["demo-skill"]}
        onCancel={vi.fn()}
        onConfirm={confirm}
      />,
    );
    expect(screen.queryByText("second")).not.toBeInTheDocument();
    await user.click(
      screen.getByRole("button", { name: "skillPool.allWorkspaces" }),
    );
    await user.click(screen.getByRole("button", { name: "common.edit" }));
    await user.click(screen.getByText("second"));
    await user.click(
      screen.getByRole("button", {
        name: "confirmation.loadSkillsToAgents (2)",
      }),
    );
    await waitFor(() =>
      expect(confirm).toHaveBeenCalledWith(["demo-skill", "second"], ["ws-a"]),
    );
  });
  it("routes the cancel click to the job canceller while a download runs", async () => {
    const user = userEvent.setup();
    const onCancel = vi.fn();
    const onCancelDownload = vi.fn();
    const onConfirm = vi.fn(() => new Promise<void>(() => {}));

    render(
      <BroadcastModal
        open
        skills={SKILLS}
        workspaces={WORKSPACES}
        initialSkillNames={["demo-skill"]}
        downloadState="running"
        onCancel={onCancel}
        onCancelDownload={onCancelDownload}
        onConfirm={onConfirm}
      />,
    );

    await user.click(
      screen.getByRole("button", { name: "skillPool.allWorkspaces" }),
    );
    await user.click(
      screen.getByRole("button", {
        name: "confirmation.loadSkillsToAgents (1)",
      }),
    );
    await waitFor(() => expect(onConfirm).toHaveBeenCalledTimes(1));

    await user.click(
      screen.getByRole("button", { name: "skills.cancelImport" }),
    );

    expect(onCancelDownload).toHaveBeenCalledTimes(1);
    expect(onCancel).not.toHaveBeenCalled();
  });
});

it("keeps unresolved pairs separate from successful pairs on each retry", () => {
  const pending = pairKey("demo-skill", "ws-a");
  const completed = pairKey("demo-skill", "ws-b");
  const props = {
    skills: [...SKILLS, { name: "second", source: "builtin" }],
    workspaces: [...WORKSPACES, { agent_id: "ws-b", skill_names: [] }],
    initialSkillNames: ["demo-skill", "second"],
    retryIds: ["ws-a", "ws-b"],
    onConfirm: vi.fn(),
    onCancel: vi.fn(),
  };
  const modal = (open: boolean, excluded: string[]) => (
    <BroadcastModal {...props} open={open} excludedPairs={new Set(excluded)} />
  );
  unconfirmedDeliveries.add(pending);
  try {
    const { rerender } = render(modal(true, []));
    const check = (count: number) => {
      expect(screen.getByRole("alert")).toHaveTextContent(
        "demo-skill → Workspace A (ws-a)",
      );
      expect(
        screen.getByRole("button", {
          name: `confirmation.loadSkillsToAgents (${count})`,
        }),
      ).toBeEnabled();
    };
    check(3);

    // After another failure the retry exclusions also contain the lock.
    rerender(modal(false, []));
    rerender(modal(true, [pending]));
    check(3);
    expect(screen.queryByText(/skills.unchangedCount/)).not.toBeInTheDocument();

    // A successful delivery to B must count once, without hiding A.
    rerender(modal(false, [pending]));
    rerender(modal(true, [pending, completed]));
    check(2);
    expect(screen.getByText("skills.unchangedCount (1)")).toBeVisible();
  } finally {
    unconfirmedDeliveries.delete(pending);
  }
});
