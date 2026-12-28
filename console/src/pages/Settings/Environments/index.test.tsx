// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import React from "react";

import { renderWithProviders } from "@/test/common_setup";

const mockApi = vi.hoisted(() => ({
  listEnvs: vi.fn(),
  listEnvCatalog: vi.fn(),
  patchEnvs: vi.fn(),
  deleteEnv: vi.fn(),
  resetEnv: vi.fn(),
}));
const mockMessage = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
  warning: vi.fn(),
  destroy: vi.fn(),
}));
const mockConfirm = vi.hoisted(() => vi.fn());
vi.mock("../../../api", () => ({ default: mockApi }));
vi.mock("../../../hooks/useAppMessage", () => ({
  useAppMessage: () => ({
    message: mockMessage,
    modal: { confirm: mockConfirm },
  }),
}));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, options?: Record<string, unknown>) =>
      options ? `${key}:${JSON.stringify(options)}` : key,
  }),
}));
vi.mock("@agentscope-ai/design", async () => {
  const actual = await vi.importActual<Record<string, unknown>>(
    "@agentscope-ai/design",
  );
  const Modal = ({
    children,
    open,
    onOk,
  }: {
    children?: React.ReactNode;
    open?: boolean;
    onOk?: () => void;
  }) =>
    open ? (
      <div role="dialog">
        {children}
        <button type="button" onClick={onOk}>
          confirm-modal
        </button>
      </div>
    ) : null;
  return {
    ...actual,
    Input: React.forwardRef<HTMLInputElement, React.ComponentProps<"input">>(
      (props, ref) => <input {...props} ref={ref} />,
    ),
    Modal: Object.assign(Modal, {
      confirm: (options: Record<string, unknown>) => mockConfirm(options),
    }),
  };
});

import EnvironmentsPage from "./index";

const timeoutSpec = {
  key: "QWENPAW_LLM_STREAM_IDLE_TIMEOUT",
  default: "30",
  effective_value: "30",
  source: "default" as const,
  description_key:
    "environments.variableDescriptions.QWENPAW_LLM_STREAM_IDLE_TIMEOUT",
  editable: true,
  value_type: "float" as const,
  readonly_reason_code: null,
  mutability: "hot_runtime" as const,
  configured: false,
};

beforeEach(() => {
  mockApi.listEnvs.mockReset().mockResolvedValue([]);
  mockApi.listEnvCatalog.mockReset().mockResolvedValue([timeoutSpec]);
  mockApi.patchEnvs.mockReset().mockResolvedValue([]);
  mockApi.deleteEnv.mockReset().mockResolvedValue([]);
  mockApi.resetEnv.mockReset().mockResolvedValue([]);
  mockMessage.success.mockReset();
  mockMessage.error.mockReset();
  mockMessage.warning.mockReset();
  mockConfirm.mockReset();
});

describe("EnvironmentsPage", () => {
  it("identifies each action without exposing the value and shows keyboard help", async () => {
    mockApi.listEnvs.mockResolvedValue([
      { key: "DEMO_A", value: "first" },
      { key: "DEMO_B", value: "second" },
    ]);
    renderWithProviders(<EnvironmentsPage />);
    const edit = await screen.findByRole("button", {
      name: "common.edit · DEMO_B",
    });
    fireEvent.focus(edit);
    expect(await screen.findByRole("tooltip")).toHaveTextContent("common.edit");
    fireEvent.blur(edit);
    fireEvent.click(
      screen.getByRole("button", { name: "environments.showValue · DEMO_A" }),
    );
    expect(
      screen.getByRole("button", { name: "environments.hideValue · DEMO_A" }),
    ).toBeVisible();
    expect(
      screen.getByRole("button", { name: "environments.showValue · DEMO_B" }),
    ).toBeVisible();
    expect(screen.queryByText("second")).toBeNull();
  });

  it("shows known defaults and custom child-process variables", async () => {
    mockApi.listEnvs.mockResolvedValue([
      { key: "QWENPAW_LLM_STREAM_IDLE_TIMEOUT", value: "30" },
      { key: "TAVILY_API_KEY", value: "secret" },
    ]);
    renderWithProviders(<EnvironmentsPage />);

    expect(
      await screen.findByText("QWENPAW_LLM_STREAM_IDLE_TIMEOUT"),
    ).toBeTruthy();
    expect(screen.getByText("TAVILY_API_KEY")).toBeTruthy();
    expect(screen.getByText("environments.source.default")).toBeTruthy();
    const customHeading = screen.getByText("environments.customSettings");
    const liveHeading = screen.getByText("environments.liveSettings");
    const readonlyHeading = screen.getByText("environments.readonlySettings");
    expect(
      customHeading.compareDocumentPosition(liveHeading) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(
      liveHeading.compareDocumentPosition(readonlyHeading) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it("adds one custom variable with incremental PATCH", async () => {
    renderWithProviders(<EnvironmentsPage />);
    await screen.findByText("QWENPAW_LLM_STREAM_IDLE_TIMEOUT");

    fireEvent.click(screen.getByText("environments.addVariable"));
    fireEvent.change(screen.getByPlaceholderText("VARIABLE_NAME"), {
      target: { value: "MY_MCP_TOKEN" },
    });
    fireEvent.change(
      screen.getByPlaceholderText("environments.valuePlaceholder"),
      { target: { value: "new-value" } },
    );
    fireEvent.click(screen.getByText("common.create"));

    await waitFor(() =>
      expect(mockApi.patchEnvs).toHaveBeenCalledWith({
        MY_MCP_TOKEN: "new-value",
      }),
    );
    expect(mockMessage.success).toHaveBeenCalled();
    expect(mockApi.listEnvCatalog).toHaveBeenCalledTimes(2);
  });

  it("masks custom values in the editor and saves edits on navigation", async () => {
    mockApi.listEnvs.mockResolvedValue([
      { key: "MY_TOKEN", value: "private-value" },
    ]);
    mockApi.listEnvCatalog.mockResolvedValue([]);
    const view = renderWithProviders(<EnvironmentsPage />);
    await screen.findByText("MY_TOKEN");
    fireEvent.click(screen.getByLabelText("common.edit · MY_TOKEN"));
    const input = screen.getByPlaceholderText("environments.valuePlaceholder");
    expect(input).toHaveAttribute("type", "password");
    expect(input).toHaveAttribute("autocomplete", "new-password");
    fireEvent.change(input, { target: { value: "updated-value" } });
    view.unmount();
    await waitFor(() =>
      expect(mockApi.patchEnvs).toHaveBeenCalledWith({
        MY_TOKEN: "updated-value",
      }),
    );
  });

  it("keeps the editor draft open when flushing fails", async () => {
    mockApi.listEnvs.mockResolvedValue([{ key: "MY_TOKEN", value: "old" }]);
    mockApi.listEnvCatalog.mockResolvedValue([]);
    mockApi.patchEnvs.mockRejectedValue(new Error("offline"));
    renderWithProviders(<EnvironmentsPage />);
    await screen.findByText("MY_TOKEN");
    fireEvent.click(screen.getByLabelText("common.edit · MY_TOKEN"));
    fireEvent.change(
      screen.getByPlaceholderText("environments.valuePlaceholder"),
      { target: { value: "draft" } },
    );
    fireEvent.click(screen.getByRole("button", { name: "common.close" }));
    await waitFor(() => expect(mockConfirm).toHaveBeenCalledOnce());
    expect(screen.getByText("common.autoSaveFailed")).toBeVisible();
    expect(mockMessage.error).not.toHaveBeenCalled();
    expect(screen.queryByText(/offline/)).toBeNull();
    expect(screen.getByRole("dialog")).toBeVisible();
    expect(
      screen.getByPlaceholderText("environments.valuePlaceholder"),
    ).toHaveValue("draft");
  });

  it("distinguishes a configured empty string from a hidden value", async () => {
    mockApi.listEnvs.mockResolvedValue([{ key: "EMPTY_VALUE", value: "" }]);
    mockApi.listEnvCatalog.mockResolvedValue([]);
    renderWithProviders(<EnvironmentsPage />);
    await screen.findByText("EMPTY_VALUE");
    expect(screen.getByText("environments.emptyValue")).toBeVisible();
    expect(
      screen.queryByLabelText(/^environments[.]showValue/),
    ).not.toBeInTheDocument();
  });

  it("retries a filtered empty-string update and returns focus without another patch", async () => {
    mockApi.listEnvs.mockResolvedValue([
      { key: "DEMO_A", value: "DEMO_FIRST" },
      { key: "DEMO_B", value: "DEMO_SECOND" },
    ]);
    mockApi.patchEnvs.mockRejectedValueOnce(new Error("offline"));
    renderWithProviders(<EnvironmentsPage />);
    await screen.findByText("DEMO_B");
    const search = screen.getByLabelText("environments.searchPlaceholder");
    fireEvent.change(search, { target: { value: "DEMO_FIRST" } });
    expect(screen.getByText("environments.noMatches")).toBeVisible();
    fireEvent.change(search, { target: { value: " demo_b " } });
    fireEvent.click(screen.getByLabelText("common.edit · DEMO_B"));
    const input = screen.getByPlaceholderText("environments.valuePlaceholder");
    fireEvent.change(input, { target: { value: "" } });
    expect(screen.getByText("environments.clearHint")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "common.close" }));
    await waitFor(() => expect(mockConfirm).toHaveBeenCalled());
    mockConfirm.mock.calls[0][0].onCancel();
    mockConfirm.mock.calls[0][0].afterClose();
    const retry = await screen.findByText("environments.retry");
    retry.focus();
    fireEvent.click(retry);
    await screen.findByText("environments.savedEmpty");
    expect(input).toHaveFocus();
    fireEvent.click(screen.getByRole("button", { name: "common.close" }));
    await waitFor(() => expect(mockApi.listEnvs).toHaveBeenCalledTimes(2));
    expect(mockApi.patchEnvs.mock.calls).toEqual([
      [{ DEMO_B: "" }],
      [{ DEMO_B: "" }],
    ]);
    expect(search).toHaveValue(" demo_b ");
  });

  it("keeps new values masked on a duplicate catalogue key and never patches on cancel", async () => {
    renderWithProviders(<EnvironmentsPage />);
    await screen.findByText(timeoutSpec.key);
    fireEvent.click(screen.getByText("environments.addVariable"));
    fireEvent.change(screen.getByPlaceholderText("VARIABLE_NAME"), {
      target: { value: timeoutSpec.key },
    });
    expect(
      screen.getByPlaceholderText("environments.valuePlaceholder"),
    ).toHaveAttribute("type", "password");
    fireEvent.click(screen.getByText("common.create"));
    expect(mockMessage.error).toHaveBeenCalled();
    fireEvent.click(screen.getByText("common.cancel"));
    expect(mockApi.patchEnvs).not.toHaveBeenCalled();
  });

  it("keeps API details out of load, create and reset feedback", async () => {
    const failure = new Error("DEMO_RESPONSE_DETAIL");
    mockApi.listEnvs.mockRejectedValueOnce(failure);
    mockApi.listEnvCatalog.mockResolvedValue([
      { ...timeoutSpec, configured: true },
    ]);
    mockApi.patchEnvs.mockRejectedValueOnce(failure);
    mockApi.resetEnv.mockRejectedValueOnce(failure);
    renderWithProviders(<EnvironmentsPage />);
    expect(await screen.findByText("environments.loadFailed")).toBeVisible();
    expect(screen.queryByText(/DEMO_RESPONSE_DETAIL/)).toBeNull();
    fireEvent.click(screen.getByText("environments.retry"));
    fireEvent.click(
      await screen.findByLabelText(
        "common.reset · QWENPAW_LLM_STREAM_IDLE_TIMEOUT",
      ),
    );
    await expect(mockConfirm.mock.calls[0][0].onOk()).rejects.toThrow(
      "environments.resetFailed",
    );
    fireEvent.click(screen.getByText("environments.addVariable"));
    fireEvent.change(screen.getByPlaceholderText("VARIABLE_NAME"), {
      target: { value: "DEMO_NEW" },
    });
    fireEvent.click(screen.getByText("common.create"));
    await waitFor(() =>
      expect(mockMessage.error.mock.calls).toEqual([
        ["environments.resetFailed"],
        ["environments.saveFailed"],
      ]),
    );
    expect(screen.getByPlaceholderText("VARIABLE_NAME")).toHaveValue(
      "DEMO_NEW",
    );
    expect(screen.queryByText(/DEMO_RESPONSE_DETAIL/)).toBeNull();
  });

  it("renders startup values as locked", async () => {
    mockApi.listEnvCatalog.mockResolvedValue([
      {
        ...timeoutSpec,
        key: "QWENPAW_WORKING_DIR",
        editable: false,
        mutability: "startup_only",
        readonly_reason_code: "startup",
      },
    ]);
    renderWithProviders(<EnvironmentsPage />);

    await screen.findByText("QWENPAW_WORKING_DIR");
    expect(
      screen.getByText("environments.readonlyReason.startup"),
    ).toBeVisible();
    expect(screen.getByText("environments.startupOnly")).toBeTruthy();
    expect(screen.queryByLabelText(/^common[.]edit/)).toBeNull();
  });

  it("opens the selected row editor without changing its neighbor", async () => {
    mockApi.listEnvCatalog.mockResolvedValue([
      {
        ...timeoutSpec,
        key: "FIRST_SETTING",
        effective_value: "first-value",
      },
      {
        ...timeoutSpec,
        key: "SECOND_SETTING",
        effective_value: "second-value",
      },
    ]);
    renderWithProviders(<EnvironmentsPage />);

    expect(await screen.findByText("FIRST_SETTING")).toBeVisible();
    expect(screen.getByText("SECOND_SETTING")).toBeVisible();
    fireEvent.click(screen.getByLabelText("common.edit · SECOND_SETTING"));

    expect(screen.getByPlaceholderText("VARIABLE_NAME")).toHaveValue(
      "SECOND_SETTING",
    );
    expect(
      screen.getByPlaceholderText("environments.valuePlaceholder"),
    ).toHaveValue("second-value");
    expect(screen.getByText("FIRST_SETTING")).toBeVisible();
    expect(screen.getByText("first-value")).toBeVisible();
    expect(mockApi.patchEnvs).not.toHaveBeenCalled();
  });

  it("resets a user-configured known value through the reset API", async () => {
    mockApi.listEnvCatalog.mockResolvedValue([
      { ...timeoutSpec, source: "user", configured: true },
    ]);
    renderWithProviders(<EnvironmentsPage />);
    await screen.findByText("QWENPAW_LLM_STREAM_IDLE_TIMEOUT");

    fireEvent.click(
      screen.getByLabelText("common.reset · QWENPAW_LLM_STREAM_IDLE_TIMEOUT"),
    );
    const options = mockConfirm.mock.calls[0][0];
    await options.onOk();

    expect(mockApi.resetEnv).toHaveBeenCalledWith(
      "QWENPAW_LLM_STREAM_IDLE_TIMEOUT",
    );
    expect(mockApi.deleteEnv).not.toHaveBeenCalled();
  });
});
