import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { clearAccessSession } from "../../../api/authSession";
import i18n from "../../../i18n";
import EnterpriseManagementPage from ".";

const api = vi.hoisted(() => ({ membership: vi.fn(), bootstrap: vi.fn() }));
vi.mock("../../../api/modules/knowledge", () => ({
  enterpriseKnowledgeApi: api,
}));
vi.mock("../../KnowledgeBase/EnterpriseMembersDialog", () => ({
  default: ({ extraActions }: { extraActions: ReactNode }) => (
    <section aria-label="企业成员列表">{extraActions}</section>
  ),
}));
vi.mock("../../KnowledgeBase/KnowledgeGovernanceDialog", () => ({
  default: () => <div role="dialog" aria-label="建库与管理规则" />,
}));

beforeEach(async () => {
  await i18n.changeLanguage("zh");
  api.membership
    .mockReset()
    .mockResolvedValue({ role: "manager", can_bootstrap: false });
  api.bootstrap.mockReset();
});

function show() {
  return render(
    <MemoryRouter initialEntries={["/enterprise-management"]}>
      <EnterpriseManagementPage />
    </MemoryRouter>,
  );
}

it("shows knowledge management as the first enterprise tab with an inline member list", async () => {
  show();
  expect(screen.getByRole("region", { name: "企业管理" })).toBeVisible();
  expect(screen.getByRole("tab", { name: "知识库管理" })).toHaveAttribute(
    "aria-selected",
    "true",
  );
  expect(
    await screen.findByRole("region", { name: "企业成员列表" }),
  ).toBeVisible();
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "建库与管理规则" }));
  expect(screen.getByRole("dialog", { name: "建库与管理规则" })).toBeVisible();
});

it("does not mount members or silently initialize governance for an unauthorized user", async () => {
  api.membership.mockResolvedValue({ role: "member", can_bootstrap: false });
  show();
  expect(
    await screen.findByText(
      "此页面仅对企业知识管理员开放，请联系企业知识管理员。",
    ),
  ).toBeVisible();
  expect(
    screen.queryByRole("region", { name: "企业成员列表" }),
  ).not.toBeInTheDocument();
  expect(api.bootstrap).not.toHaveBeenCalled();
});

it("removes the member panel and open rules after authority is revoked while away", async () => {
  show();
  await screen.findByRole("region", { name: "企业成员列表" });
  fireEvent.click(screen.getByRole("button", { name: "建库与管理规则" }));
  api.membership.mockResolvedValue({ role: "member", can_bootstrap: false });
  act(() => {
    document.dispatchEvent(new Event("visibilitychange"));
  });
  await screen.findByText(
    "此页面仅对企业知识管理员开放，请联系企业知识管理员。",
  );
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(
    screen.queryByRole("region", { name: "企业成员列表" }),
  ).not.toBeInTheDocument();
});

it("drops the previous identity and ignores its late membership response", async () => {
  let resolvePrevious!: (value: unknown) => void;
  api.membership.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        resolvePrevious = resolve;
      }),
  );
  show();
  await waitFor(() => expect(api.membership).toHaveBeenCalledTimes(1));
  api.membership.mockResolvedValue({ role: null, can_bootstrap: false });
  act(() => clearAccessSession());
  await screen.findByText(
    "此页面仅对企业知识管理员开放，请联系企业知识管理员。",
  );
  await act(async () => {
    resolvePrevious({ role: "manager", can_bootstrap: false });
  });
  expect(
    screen.queryByRole("region", { name: "企业成员列表" }),
  ).not.toBeInTheDocument();
});

it("fails closed and allows retry when membership loading fails", async () => {
  api.membership.mockRejectedValueOnce(new Error("unavailable"));
  show();
  expect(await screen.findByText(i18n.t("knowledge.loadFailed"))).toBeVisible();
  expect(
    screen.queryByRole("region", { name: "企业成员列表" }),
  ).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "刷新" }));
  expect(
    await screen.findByRole("region", { name: "企业成员列表" }),
  ).toBeVisible();
});
