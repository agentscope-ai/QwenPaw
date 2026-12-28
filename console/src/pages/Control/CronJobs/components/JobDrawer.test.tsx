// @vitest-environment jsdom
/**
 * JobDrawer render tests — regression family: cron job create/edit form.
 * Covers the conditional schedule blocks (cron/once, cronType variants),
 * the save_result_to_inbox auto-default logic, dispatch target option
 * merging/filtering and the submit/cancel footer actions.
 *
 * @agentscope-ai/design is globally aliased to a thin stub (see
 * src/test/design-mock.ts) that lacks Drawer/Select/Checkbox and a real
 * Form, so this file re-mocks the package: the design Form is replaced by
 * the real antd Form (the design one is a styled wrapper around it, so
 * shouldUpdate render props and Form.useWatch behave exactly like in
 * production), DatePicker/TimePicker become plain inputs because jsdom has
 * no layout engine, and Select becomes a native <select> that stays form
 * bindable while exposing its rendered options for assertions.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import {
  render,
  screen,
  fireEvent,
  act,
  waitFor,
} from "@testing-library/react";
import React from "react";
import dayjs from "dayjs";
import { Form } from "antd";
import type { FormInstance } from "antd";
import { SettingsSearchRequest } from "@/pages/SettingsCenter/SettingsSearchRequest";
import type { SettingsSearchTarget } from "@/plugins/settingsSearch";
import type {
  CronJobSpecOutput,
  CronDispatchTargetItem,
} from "../../../../api/types";

// ---- Hoisted mocks ---------------------------------------------------------

const capturedSelects = vi.hoisted(() => new Map<string, unknown[]>());

vi.mock("../../../../hooks/useAppMessage", () => ({
  useAppMessage: () => ({ message: { destroy: vi.fn(), error: vi.fn() } }),
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string) => key,
    i18n: { language: "en", resolvedLanguage: "en" },
  }),
}));

vi.mock("antd", async () => {
  const actual = await vi.importActual<Record<string, unknown>>("antd");
  return {
    ...actual,
    AutoComplete: (props: Record<string, unknown>) => {
      capturedSelects.set(
        String(props.id ?? props.placeholder ?? ""),
        (props.options ?? []) as unknown[],
      );
      return React.createElement(
        actual.AutoComplete as React.ComponentType<Record<string, unknown>>,
        props,
      );
    },
    DatePicker: (props: Record<string, unknown>) => (
      <input
        data-testid="date-picker"
        placeholder={String(props.placeholder ?? "")}
      />
    ),
    TimePicker: (props: Record<string, unknown>) => (
      <input
        data-testid="time-picker"
        placeholder={String(props.placeholder ?? "")}
      />
    ),
  };
});

vi.mock("@agentscope-ai/design", async () => {
  // importActual resolves through the test alias to src/test/design-mock.ts;
  // reuse its Button/Input/Switch stubs, replace the rest with functional
  // equivalents so the real form logic stays under test.
  const stub = await vi.importActual<Record<string, unknown>>(
    "@agentscope-ai/design",
  );
  const antdActual = await vi.importActual<Record<string, unknown>>("antd");
  const AntdForm = antdActual.Form as Record<string, unknown>;
  const AntdCheckbox = antdActual.Checkbox as Record<string, unknown>;

  const Drawer = ({
    open,
    title,
    footer,
    children,
  }: {
    open?: boolean;
    title?: React.ReactNode;
    footer?: React.ReactNode;
    children?: React.ReactNode;
  }) =>
    open ? (
      <div role="dialog">
        <div>{title}</div>
        {children}
        <div>{footer}</div>
      </div>
    ) : null;

  interface OptionLike {
    value: string;
    label: React.ReactNode;
  }

  const SelectOption = ({
    value,
    children,
  }: {
    value: string;
    children?: React.ReactNode;
  }) => <option value={value}>{children}</option>;

  const Select = Object.assign(
    ({
      value,
      onChange,
      onBlur,
      onSearch,
      options = [],
      placeholder,
      children,
    }: {
      value?: string;
      onChange?: (value: string) => void;
      onBlur?: () => void;
      onSearch?: (value: string) => void;
      options?: OptionLike[];
      placeholder?: string;
      children?: React.ReactNode;
    }) => {
      capturedSelects.set(placeholder ?? "", options);
      return (
        <>
          {onSearch ? (
            <input
              data-testid={`search-${placeholder}`}
              onChange={(e) => onSearch(e.target.value)}
            />
          ) : null}
          <select
            value={value ?? ""}
            data-placeholder={placeholder}
            onChange={(e) => onChange?.(e.target.value)}
            onBlur={onBlur}
          >
            <option value="">{placeholder}</option>
            {options.map((o) => (
              <option key={o.value} value={o.value}>
                {String(o.label)}
              </option>
            ))}
            {children}
          </select>
        </>
      );
    },
    { Option: SelectOption },
  );

  return {
    ...stub,
    Drawer,
    Select,
    Checkbox: AntdCheckbox,
    Form: AntdForm,
  };
});

vi.mock("@/components/interaction/SettingsDrawer", () => ({
  SettingsDrawer: ({
    open,
    title,
    children,
    footer,
    onClose,
  }: {
    open: boolean;
    title: React.ReactNode;
    children: React.ReactNode;
    footer: React.ReactNode;
    onClose: () => void;
  }) =>
    open ? (
      <div role="dialog">
        <button aria-label="common.close" onClick={onClose} />
        {title}
        {children}
        {footer}
      </div>
    ) : null,
}));
vi.mock("@/components/interaction/DurationWheel", () => ({
  DurationWheel: ({
    compact,
    value,
    onChange,
  }: {
    compact?: boolean;
    value: number;
    onChange: (value: number) => void;
  }) => (
    <input
      data-testid="time-picker"
      data-compact={compact}
      type="number"
      value={value}
      onChange={(event) => onChange(Number(event.target.value))}
    />
  ),
}));

import { JobDrawer } from "./JobDrawer";

// ---- Fixtures --------------------------------------------------------------

const TARGET_ITEMS: CronDispatchTargetItem[] = [
  { channel: "console", user_id: "u1", session_id: "s1" },
  { channel: "console", user_id: "u2", session_id: "s2" },
  { channel: "telegram", user_id: "u3", session_id: "s3" },
] as unknown as CronDispatchTargetItem[];

interface DrawerOverrides {
  searchTarget?: SettingsSearchTarget;
  editingJob?: CronJobSpecOutput | null;
  targetItems?: CronDispatchTargetItem[];
  targetChannels?: string[];
  onClose?: () => void;
  onSubmit?: (values: CronJobSpecOutput) => void;
  onReloadTargets?: () => Promise<void>;
}

function Harness({
  overrides = {},
  onReady,
}: {
  overrides?: DrawerOverrides;
  onReady?: (form: FormInstance) => void;
}) {
  const [form] = Form.useForm();
  React.useEffect(() => {
    onReady?.(form as unknown as FormInstance);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return (
    <JobDrawer
      open
      editingJob={overrides.editingJob ?? null}
      form={form as never}
      saving={false}
      targetItems={overrides.targetItems ?? TARGET_ITEMS}
      targetChannels={overrides.targetChannels ?? ["console"]}
      targetsLoading={false}
      onReloadTargets={overrides.onReloadTargets ?? (async () => undefined)}
      onClose={overrides.onClose ?? (() => undefined)}
      onSubmit={overrides.onSubmit ?? (() => undefined)}
    />
  );
}

function renderDrawer(overrides: DrawerOverrides = {}) {
  const onClose = overrides.onClose ?? vi.fn();
  const onSubmit = overrides.onSubmit ?? vi.fn();
  const onReloadTargets =
    overrides.onReloadTargets ?? vi.fn().mockResolvedValue(undefined);
  let formRef: FormInstance | undefined;
  const view = render(
    <SettingsSearchRequest.Provider value={overrides.searchTarget ?? null}>
      <Harness
        overrides={{ ...overrides, onClose, onSubmit, onReloadTargets }}
        onReady={(f) => {
          formRef = f;
        }}
      />
    </SettingsSearchRequest.Provider>,
  );
  const getForm = () => formRef as FormInstance;
  return { view, getForm, onClose, onSubmit, onReloadTargets };
}

// ---- Tests -----------------------------------------------------------------

describe("JobDrawer open lifecycle", () => {
  it("explains hidden output modes without changing the message task", async () => {
    const { getForm, onSubmit } = renderDrawer({
      searchTarget: {
        page: "cron-jobs",
        label: "cronJobs.dispatchMode",
        targetId: "cronJobs.dispatchMode",
        tabId: "delivery",
        surface: "cron-job",
      },
    });
    act(() => getForm().setFieldValue("task_type", "text"));
    expect(
      await screen.findByText("settingsCenter.searchAgentTaskOnly"),
    ).toBeVisible();
    expect(getForm().getFieldValue("task_type")).toBe("text");
    expect(onSubmit).not.toHaveBeenCalled();
  });
  it("opens the requested model field without submitting or changing its type", async () => {
    const { getForm, onSubmit } = renderDrawer({
      searchTarget: {
        page: "cron-jobs",
        label: "cronJobs.executionModel",
        targetId: "cronJobs.executionModel",
        tabId: "delivery",
        surface: "cron-job",
      },
    });
    await waitFor(() =>
      expect(
        document.querySelector(
          '[data-settings-target="cronJobs.executionModel"]',
        ),
      ).toBeVisible(),
    );
    act(() => getForm().setFieldValue("task_type", "text"));
    expect(
      await screen.findByText("settingsCenter.searchAgentTaskOnly"),
    ).toBeVisible();
    expect(getForm().getFieldValue("task_type")).toBe("text");
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("renders the create title, base fields and reloads targets on open", async () => {
    const { onReloadTargets } = renderDrawer();
    expect(await screen.findByText("cronJobs.createJob")).toBeInTheDocument();
    expect(
      screen.getByPlaceholderText("cronJobs.jobNamePlaceholder"),
    ).toBeInTheDocument();
    expect(screen.getByText("cronJobs.editor.enabled")).toBeInTheDocument();
    expect(screen.getByText("cronJobs.saveResultToInbox")).toBeInTheDocument();
    await waitFor(() => expect(onReloadTargets).toHaveBeenCalledTimes(1));
  });

  it("keeps the technical id out of the editor", () => {
    const job = { id: "job-1", name: "n" } as unknown as CronJobSpecOutput;
    renderDrawer({ editingJob: job });
    expect(screen.getByText("cronJobs.editJob")).toBeInTheDocument();
    expect(screen.queryByText("cronJobs.id")).not.toBeInTheDocument();
    expect(screen.queryByText("common.create")).not.toBeInTheDocument();
  });

  it("renders nothing when closed", () => {
    function ClosedHarness() {
      const [form] = Form.useForm();
      return (
        <JobDrawer
          open={false}
          editingJob={null}
          form={form as never}
          saving={false}
          targetItems={[]}
          targetChannels={[]}
          targetsLoading={false}
          onReloadTargets={async () => undefined}
          onClose={() => undefined}
          onSubmit={() => undefined}
        />
      );
    }
    const { container } = render(<ClosedHarness />);
    expect(container.textContent).not.toContain("cronJobs.createJob");
  });

  it("logs (does not throw) when reloading targets rejects", async () => {
    const errSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    renderDrawer({
      onReloadTargets: () => Promise.reject(new Error("boom")),
    });
    await waitFor(() => expect(errSpy).toHaveBeenCalled());
    errSpy.mockRestore();
  });
});

describe("JobDrawer advanced settings", () => {
  it("keeps the payload timeout precise above the former slider range", async () => {
    const { getForm } = renderDrawer();
    fireEvent.click(await screen.findByText("cronJobs.editor.advanced"));
    const input = screen.getByRole("spinbutton", {
      name: /cronJobs.runtimeTimeoutSeconds/,
    });
    fireEvent.change(input, { target: { value: "3700" } });
    fireEvent.blur(input);
    expect(getForm().getFieldValue(["runtime", "timeout_seconds"])).toBe(3700);
  });

  it("explains approval inline and retains the accessible timeout hint", async () => {
    renderDrawer();
    fireEvent.click(await screen.findByText("cronJobs.editor.advanced"));
    const hint = await screen.findByText("cronJobs.toolSafetyTooltip");
    expect(hint).toBeVisible();
    expect(
      document.querySelector(`[aria-describedby="${hint.id}"]`),
    ).toBeTruthy();
    expect(
      screen.getByRole("spinbutton", {
        name: /cronJobs.runtimeTimeoutSeconds.*cronJobs.timeoutSecondsTooltip/,
      }),
    ).toBeTruthy();
  });
});

describe("JobDrawer schedule blocks", () => {
  it("opens a compact daily picker and exposes weekday toggle buttons after switching", async () => {
    const { getForm } = renderDrawer();
    fireEvent.click(await screen.findByText("09:00"));
    expect(await screen.findByTestId("time-picker")).toHaveAttribute(
      "data-compact",
      "true",
    );

    fireEvent.click(screen.getByText("common.confirm"));
    act(() => getForm().setFieldValue("cronType", "weekly"));
    expect(
      await screen.findByRole("group", { name: "cronJobs.cronDaysOfWeek" }),
    ).toBeVisible();
    const mon = screen.getByRole("button", { name: "Monday" });
    fireEvent.click(mon);
    fireEvent.click(screen.getByRole("button", { name: "Sunday" }));
    expect(mon).toHaveAttribute("aria-pressed", "true");
    expect(getForm().getFieldValue("cronDaysOfWeek")).toEqual(["mon", "sun"]);
  });

  it("keeps custom cron syntax available without inline explanation", async () => {
    const { getForm } = renderDrawer();
    act(() => {
      getForm().setFieldValue("cronType", "custom");
    });
    await waitFor(() =>
      expect(
        screen.getByText("cronJobs.cronCustomExpression"),
      ).toBeInTheDocument(),
    );
    expect(screen.getByPlaceholderText("0 9 * * *")).toBeInTheDocument();
  });

  it("switches to once mode: run-at picker plus repeat controls that follow end type", async () => {
    const { getForm } = renderDrawer();
    act(() => {
      getForm().setFieldsValue({ scheduleType: "once" });
    });
    await waitFor(() =>
      expect(screen.getByText("cronJobs.onceRunAt")).toBeInTheDocument(),
    );
    expect(screen.getByTestId("date-picker")).toBeInTheDocument();

    act(() => {
      getForm().setFieldsValue({ onceRepeatEnabled: true });
    });
    await waitFor(() =>
      expect(screen.getByText("cronJobs.repeatEveryDays")).toBeInTheDocument(),
    );
    expect(screen.getByText("cronJobs.repeatEndType")).toBeInTheDocument();

    act(() => {
      getForm().setFieldsValue({ onceRepeatEndType: "until" });
    });
    await waitFor(() =>
      expect(screen.getByText("cronJobs.repeatUntil")).toBeInTheDocument(),
    );

    act(() => {
      getForm().setFieldsValue({ onceRepeatEndType: "count" });
    });
    await waitFor(() =>
      expect(screen.getByText("cronJobs.repeatCount")).toBeInTheDocument(),
    );
  });

  it("hides the cron-only time picker in once mode", async () => {
    const { getForm } = renderDrawer();
    expect(await screen.findByText("09:00")).toBeVisible();
    act(() => {
      getForm().setFieldsValue({ scheduleType: "once" });
    });
    await waitFor(() =>
      expect(screen.getByText("cronJobs.onceRunAt")).toBeInTheDocument(),
    );
    expect(screen.queryByText("09:00")).not.toBeInTheDocument();
    expect(screen.getByTestId("date-picker")).toBeVisible();
  });
});

describe("JobDrawer save_result_to_inbox auto default", () => {
  it("is off for text+cron jobs (the message itself is the deliverable)", async () => {
    const { getForm } = renderDrawer();
    act(() => {
      getForm().setFieldsValue({ task_type: "text" });
    });
    await waitFor(() =>
      expect(getForm().getFieldValue("save_result_to_inbox")).toBe(false),
    );
  });

  it("flips back to on when the task type returns to agent", async () => {
    const { getForm } = renderDrawer();
    act(() => {
      getForm().setFieldsValue({ task_type: "text" });
    });
    await waitFor(() =>
      expect(getForm().getFieldValue("save_result_to_inbox")).toBe(false),
    );
    act(() => {
      getForm().setFieldsValue({ task_type: "agent" });
    });
    await waitFor(() =>
      expect(getForm().getFieldValue("save_result_to_inbox")).toBe(true),
    );
  });

  it("stops overriding after the user touched the switch", async () => {
    const { getForm } = renderDrawer();
    act(() => {
      getForm().setFieldsValue({ task_type: "text" });
    });
    await waitFor(() =>
      expect(getForm().getFieldValue("save_result_to_inbox")).toBe(false),
    );
    expect(
      screen.getByText("cronJobs.editor.delivery").closest("button"),
    ).toHaveAttribute("aria-expanded", "true");
    // click the switch under the save_result_to_inbox field: the stub
    // renders it as a checkbox input inside the ant form item
    const hint = screen.getByText("cronJobs.editor.fallback");
    expect(hint).toBeVisible();
    const label = screen.getByText("cronJobs.saveResultToInbox");
    const item = label.closest(".ant-form-item") as HTMLElement;
    const checkbox = item.querySelector('input[type="checkbox"]');
    expect(checkbox).toBeTruthy();
    act(() => {
      fireEvent.click(checkbox as HTMLElement);
    });
    await waitFor(() =>
      expect(getForm().getFieldValue("save_result_to_inbox")).toBe(true),
    );
    expect(hint).toBeVisible();
    // even though text+cron would force it off, the touched flag wins
    await new Promise((r) => setTimeout(r, 50));
    expect(getForm().getFieldValue("save_result_to_inbox")).toBe(true);
  });
});

describe("JobDrawer dispatch target options", () => {
  const optionLabels = (placeholder: string) =>
    (capturedSelects.get(placeholder) ?? []).map(
      (o) => (o as { label: string }).label,
    );

  beforeEach(() => {
    capturedSelects.clear();
  });

  it("locates ID settings without switching away from conversation delivery", async () => {
    const { onSubmit } = renderDrawer({
      searchTarget: {
        page: "cron-jobs",
        label: "User ID",
        targetId: "cronJobs.dispatchTargetUserId",
        tabId: "delivery",
        surface: "cron-job",
      },
    });
    await waitFor(() =>
      expect(document.querySelector("[data-conversation]")).toBeVisible(),
    );
    expect(
      screen.queryByRole("combobox", { name: /cronJobs.dispatchTargetUserId/ }),
    ).toBeNull();
    expect(
      screen
        .getByText("cronJobs.editor.manual")
        .closest("[data-settings-target]"),
    ).toHaveAttribute("data-settings-target", "cronJobs.dispatchTargetUserId");
    expect(onSubmit).not.toHaveBeenCalled();
  });
  it("accepts typed user and session IDs without selecting an option", async () => {
    const { getForm } = renderDrawer();
    expect(
      screen.getByText("cronJobs.editor.delivery").closest("button"),
    ).toHaveAttribute("aria-expanded", "true");
    fireEvent.click(screen.getByText("cronJobs.editor.manual"));
    fireEvent.change(
      screen.getByRole("combobox", { name: /cronJobs.dispatchTargetUserId/ }),
      {
        target: { value: "custom-user" },
      },
    );
    fireEvent.blur(
      screen.getByRole("combobox", { name: /cronJobs.dispatchTargetUserId/ }),
    );
    fireEvent.change(
      screen.getByRole("combobox", {
        name: /cronJobs.dispatchTargetSessionId/,
      }),
      {
        target: { value: "custom-session" },
      },
    );
    fireEvent.blur(
      screen.getByRole("combobox", {
        name: /cronJobs.dispatchTargetSessionId/,
      }),
    );
    expect(getForm().getFieldValue(["dispatch", "target", "user_id"])).toBe(
      "custom-user",
    );
    expect(getForm().getFieldValue(["dispatch", "target", "session_id"])).toBe(
      "custom-session",
    );
  });

  it("selects an existing ID from the real autocomplete menu", async () => {
    const { getForm } = renderDrawer();
    expect(
      screen.getByText("cronJobs.editor.delivery").closest("button"),
    ).toHaveAttribute("aria-expanded", "true");
    fireEvent.click(screen.getByText("cronJobs.editor.manual"));
    fireEvent.mouseDown(
      screen.getByRole("combobox", { name: /cronJobs.dispatchTargetUserId/ }),
    );
    fireEvent.change(
      screen.getByRole("combobox", { name: /cronJobs.dispatchTargetUserId/ }),
      {
        target: { value: "u" },
      },
    );
    fireEvent.click(
      await screen.findByText("u1", {
        selector: ".ant-select-item-option-content",
      }),
    );
    expect(getForm().getFieldValue(["dispatch", "target", "user_id"])).toBe(
      "u1",
    );
  });

  it("isolates conversation and manual IDs by channel even after folding", async () => {
    const { getForm } = renderDrawer({
      targetChannels: ["console", "telegram"],
    });
    const getTarget = () => getForm().getFieldValue(["dispatch", "target"]);
    const selectChannel = (value: string) =>
      fireEvent.change(
        screen.getByRole("combobox", { name: /cronJobs.editor.channel/ }),
        { target: { value } },
      );
    act(() =>
      getForm().setFieldsValue({
        dispatch: { target: { user_id: "u1", session_id: "s1" } },
      }),
    );
    fireEvent.click(screen.getByText("cronJobs.editor.manual"));
    expect(getTarget()).toEqual({ user_id: "", session_id: "" });
    fireEvent.change(
      screen.getByRole("combobox", { name: /cronJobs.dispatchTargetUserId/ }),
      { target: { value: "operator" } },
    );
    fireEvent.change(
      screen.getByRole("combobox", {
        name: /cronJobs.dispatchTargetSessionId/,
      }),
      { target: { value: "pending" } },
    );
    fireEvent.click(screen.getByText("cronJobs.editor.delivery"));
    fireEvent.click(screen.getByText("cronJobs.editor.delivery"));
    selectChannel("telegram");
    expect(getTarget()).toEqual({ user_id: "", session_id: "" });
    selectChannel("console");
    expect(getTarget()).toEqual({ user_id: "u1", session_id: "s1" });
    fireEvent.click(screen.getByText("cronJobs.editor.manual"));
    expect(getTarget()).toEqual({ user_id: "operator", session_id: "pending" });
  });

  it("shows ID fields directly when no chats exist and hides inactive modes", async () => {
    const { getForm } = renderDrawer({ targetItems: [] });
    expect(await screen.findByText("cronJobs.editor.noTargets")).toBeVisible();
    expect(screen.getByText("cronJobs.dispatchTargetUserId")).toBeVisible();
    act(() => getForm().setFieldValue(["dispatch", "silent"], true));
    expect(screen.getByText("cronJobs.dispatchMode")).not.toBeVisible();
    act(() => getForm().setFieldValue("task_type", "text"));
    expect(screen.getByText("cronJobs.silentDelivery")).not.toBeVisible();
    expect(screen.getByText("cronJobs.dispatchMode")).not.toBeVisible();
  });

  it("lists backend channels in the channel select", async () => {
    renderDrawer();
    await screen.findByText("cronJobs.createJob");
    await waitFor(() =>
      expect(optionLabels("dispatch_channel")).toContain(
        "channels.channelNames.console",
      ),
    );
  });

  it("filters user options by the selected channel", async () => {
    renderDrawer();
    await screen.findByText("cronJobs.createJob");
    await waitFor(() =>
      expect(capturedSelects.get("dispatch_target_user_id")).toBeDefined(),
    );
    expect(optionLabels("dispatch_target_user_id")).toEqual(
      expect.arrayContaining(["u1", "u2"]),
    );
    expect(optionLabels("dispatch_target_user_id")).not.toContain("u3");
  });

  it("filters session options by channel and selected user", async () => {
    const { getForm } = renderDrawer();
    await screen.findByText("cronJobs.createJob");
    act(() => {
      getForm().setFieldValue(["dispatch", "target", "user_id"], "u1");
    });
    await waitFor(() =>
      expect(optionLabels("dispatch_target_session_id")).toEqual(["s1"]),
    );
  });

  it("keeps a user-typed channel option merged into the list", async () => {
    const { getForm } = renderDrawer();
    await screen.findByText("cronJobs.createJob");
    act(() => {
      getForm().setFieldValue(["dispatch", "channel"], "my-custom-channel");
    });
    await waitFor(() =>
      expect(optionLabels("dispatch_channel")).toContain("my-custom-channel"),
    );
  });

  it("merges a typed search term into the channel option list", async () => {
    renderDrawer();
    await screen.findByText("cronJobs.createJob");
    expect(
      screen.getByText("cronJobs.editor.delivery").closest("button"),
    ).toHaveAttribute("aria-expanded", "true");
    // Free text is a committed form value, not an uncommitted search query.
    const searchInput = screen.getByRole("combobox", {
      name: /cronJobs.editor.channel/,
    });
    act(() => {
      fireEvent.change(searchInput, { target: { value: "typed-channel" } });
    });
    await waitFor(() =>
      expect(optionLabels("dispatch_channel")).toContain("typed-channel"),
    );
  });
});

describe("JobDrawer request input validation", () => {
  it("submits a plain-text task as a user message without requiring JSON input", async () => {
    const onSubmit = vi.fn();
    const { getForm } = renderDrawer({ onSubmit });
    await screen.findByText("cronJobs.createJob");
    act(() => {
      getForm().setFieldsValue({
        name: "weather",
        task_type: "agent",
        dispatch: {
          channel: "console",
          target: { user_id: "u1", session_id: "s1" },
        },
      });
    });
    fireEvent.change(
      screen.getByPlaceholderText("cronJobs.requestTextPlaceholder"),
      {
        target: { value: "杭州今天天气如何？" },
      },
    );
    fireEvent.click(screen.getByText("common.create"));
    await waitFor(() => expect(onSubmit).toHaveBeenCalledOnce());
    expect(JSON.parse(onSubmit.mock.calls[0][0].request.input)).toEqual([
      { role: "user", content: [{ type: "text", text: "杭州今天天气如何？" }] },
    ]);
    expect(screen.queryByText("cronJobs.requestInputExample")).toBeNull();
  });

  it("accepts valid JSON and rejects malformed JSON for agent tasks", async () => {
    const onSubmit = vi.fn();
    const { getForm } = renderDrawer({ onSubmit });
    await screen.findByText("cronJobs.createJob");

    // malformed JSON: submission is blocked with the validator error
    act(() => {
      getForm().setFieldsValue({
        name: "j",
        task_type: "agent",
        request: { input: "{not-json", user_id: "", session_id: "" },
        dispatch: {
          channel: "console",
          target: { user_id: "u1", session_id: "s1" },
        },
      });
    });
    fireEvent.click(screen.getByText("common.create"));
    await waitFor(() =>
      expect(
        screen.getByText("cronJobs.invalidJsonFormat"),
      ).toBeInTheDocument(),
    );
    expect(onSubmit).not.toHaveBeenCalled();

    // valid JSON: the validator lets the form through
    act(() => {
      getForm().setFieldValue(["request", "input"], '[{"role":"user"}]');
    });
    fireEvent.click(screen.getByText("common.create"));
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
  });
});

describe("JobDrawer task type effects", () => {
  it("forces silent off and disables the switch when the task type is text", async () => {
    const { getForm } = renderDrawer();
    // silent delivery only makes sense for agent tasks
    act(() => {
      getForm().setFieldValue(["dispatch", "silent"], true);
    });
    act(() => {
      getForm().setFieldsValue({ task_type: "text" });
    });
    await waitFor(() =>
      expect(getForm().getFieldValue(["dispatch", "silent"] as never)).toBe(
        false,
      ),
    );
  });
});

describe("JobDrawer footer actions", () => {
  it("reveals required fields on collapsed sections when creation is blocked", async () => {
    const { getForm, onSubmit } = renderDrawer();
    act(() => getForm().setFieldValue("name", "new task"));
    fireEvent.click(screen.getByText("common.create"));
    await waitFor(() =>
      expect(screen.getByText("cronJobs.pleaseInputRequest")).toBeVisible(),
    );
    expect(onSubmit).not.toHaveBeenCalled();
    act(() =>
      getForm().setFieldValue(["request", "input"], '[{"role":"user"}]'),
    );
    fireEvent.click(screen.getByText("common.create"));
    await waitFor(() =>
      expect(
        screen.getByText("cronJobs.editor.find").closest("select"),
      ).toBeVisible(),
    );
    expect(screen.getByText("cronJobs.pleaseInputUserId")).not.toBeVisible();
    fireEvent.click(screen.getByText("cronJobs.editor.manual"));
    await waitFor(() =>
      expect(screen.getByText("cronJobs.pleaseInputUserId")).toBeVisible(),
    );
    expect(onSubmit).not.toHaveBeenCalled();
    act(() =>
      getForm().setFieldsValue({
        dispatch: {
          channel: "console",
          target: { user_id: "u1", session_id: "s1" },
        },
      }),
    );
    fireEvent.click(screen.getByText("common.create"));
    await waitFor(() => expect(onSubmit).toHaveBeenCalledOnce());
  });

  it("cancel calls onClose", () => {
    const onClose = vi.fn();
    renderDrawer({ onClose });
    fireEvent.click(screen.getByText("common.cancel"));
    expect(onClose).toHaveBeenCalled();
  });

  it("save submits the form and hands the values to onSubmit", async () => {
    const onSubmit = vi.fn();
    const { getForm } = renderDrawer({ onSubmit });
    await screen.findByText("cronJobs.createJob");
    act(() => {
      getForm().setFieldsValue({
        name: "my-job",
        task_type: "text",
        text: "say hi",
        dispatch: {
          channel: "console",
          target: { user_id: "u1", session_id: "s1" },
        },
      });
    });
    fireEvent.click(screen.getByText("common.create"));
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    expect(onSubmit.mock.calls[0][0]).toMatchObject({
      name: "my-job",
      task_type: "text",
      text: "say hi",
    });
  });
});

describe("JobDrawer explicit edits", () => {
  it("keeps time and content edits as drafts until Save is clicked", async () => {
    const onSubmit = vi.fn();
    const { getForm, onClose } = renderDrawer({
      onSubmit,
      editingJob: { id: "existing", name: "Before" } as CronJobSpecOutput,
    });
    const messages = [
      {
        role: "user",
        content: [{ type: "text", text: "Original report" }],
      },
    ];
    const input = JSON.stringify(messages, null, 2);
    act(() =>
      getForm().setFieldsValue({
        id: "existing",
        name: "Before",
        task_type: "agent",
        request: { input, request_context: { project_dir: "/workspace" } },
        meta: { custom: "preserved" },
        cronTime: dayjs().hour(8).minute(30),
        dispatch: {
          channel: "console",
          target: { user_id: "admin", session_id: "default" },
        },
      }),
    );
    fireEvent.click(await screen.findByText("08:30"));
    fireEvent.change(await screen.findByTestId("time-picker"), {
      target: { value: "585" },
    });
    fireEvent.click(screen.getByText("common.confirm"));
    expect(
      screen.getByPlaceholderText("cronJobs.requestTextPlaceholder"),
    ).toBeVisible();
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 1100));
    });
    expect(onSubmit).not.toHaveBeenCalled();
    expect(
      screen.getByPlaceholderText("cronJobs.requestTextPlaceholder"),
    ).toHaveValue("Original report");
    fireEvent.click(screen.getByText("cronJobs.jsonMode"));
    expect(
      screen.getByPlaceholderText("cronJobs.requestTextPlaceholder"),
    ).toHaveValue(input);
    fireEvent.click(screen.getByText("cronJobs.textMode"));
    const draft = getForm().getFieldValue(["request", "input"]);
    expect(typeof draft).toBe("string");
    expect(JSON.parse(draft)).toEqual(messages);

    fireEvent.click(screen.getByRole("button", { name: "common.save" }));
    await waitFor(() => expect(onSubmit).toHaveBeenCalledOnce());
    expect(onSubmit.mock.calls[0][0].request.input).toBe(draft);
    expect(onSubmit.mock.calls[0][0].request.request_context).toEqual({
      project_dir: "/workspace",
    });
    expect(onSubmit.mock.calls[0][0].meta).toEqual({ custom: "preserved" });
    expect(onSubmit.mock.calls[0][0].cronTime.format("HH:mm")).toBe("09:45");
    expect(onClose).not.toHaveBeenCalled();
    expect(screen.queryByText("common.create")).not.toBeInTheDocument();
  });

  it.each(["common.cancel", "common.close"])(
    "%s discards an invalid edit without submitting it",
    async (action) => {
      const { getForm, onSubmit, onClose } = renderDrawer({
        editingJob: { id: "existing", name: "Before" } as CronJobSpecOutput,
      });
      act(() =>
        getForm().setFieldsValue({ name: "Before", request: { input: "" } }),
      );
      expect(
        screen.getByPlaceholderText("cronJobs.requestTextPlaceholder"),
      ).toBeVisible();
      fireEvent.click(screen.getByText("cronJobs.jsonMode"));
      fireEvent.change(
        screen.getByPlaceholderText("cronJobs.requestTextPlaceholder"),
        { target: { value: "{invalid" } },
      );
      await screen.findByText("cronJobs.invalidJsonFormat");
      fireEvent.click(screen.getByRole("button", { name: action }));
      expect(onClose).not.toHaveBeenCalled();
      fireEvent.click(await screen.findByText("common.discardAndClose"));
      await waitFor(() => expect(onClose).toHaveBeenCalledOnce());
      expect(onSubmit).not.toHaveBeenCalled();
    },
  );

  it("reveals an invalid content field when Save is clicked", async () => {
    const { getForm, onSubmit } = renderDrawer({
      editingJob: { id: "existing", name: "Before" } as CronJobSpecOutput,
    });
    act(() =>
      getForm().setFieldsValue({ name: "Before", request: { input: "" } }),
    );
    fireEvent.click(screen.getByRole("button", { name: "common.save" }));
    await waitFor(() =>
      expect(screen.getByText("cronJobs.pleaseInputRequest")).toBeVisible(),
    );
    await waitFor(() =>
      expect(screen.getByText("cronJobs.pleaseInputRequest")).toBeVisible(),
    );
    expect(onSubmit).not.toHaveBeenCalled();
  });
});

describe("visual recurring schedules", () => {
  it("offers intervals and monthly dates without exposing a Cron input", async () => {
    const { getForm } = renderDrawer();
    expect(screen.queryByPlaceholderText("0 9 * * *")).not.toBeInTheDocument();
    fireEvent.change(
      screen.getByText("cronJobs.cronTypeMinutes").closest("select")!,
      { target: { value: "minutes" } },
    );
    expect(
      await screen.findByText("cronJobs.intervalMinutes"),
    ).toBeInTheDocument();
    expect(getForm().getFieldValue("cronInterval")).toBe(5);
    fireEvent.change(
      screen.getByText("cronJobs.cronTypeMonthly").closest("select")!,
      { target: { value: "monthly" } },
    );
    expect(await screen.findByText("cronJobs.monthDay")).toBeInTheDocument();
    expect(screen.queryByText("cronJobs.shortMonthHint")).toBeNull();
    expect(getForm().getFieldValue("cronMonthDay")).toBe(1);
    act(() => getForm().setFieldValue("cronMonthDay", 31));
    expect(await screen.findByText("cronJobs.shortMonthHint")).toBeVisible();
    expect(screen.queryByPlaceholderText("0 9 * * *")).not.toBeInTheDocument();
  });
});
describe("JobDrawer split editor", () => {
  it("cancels the temporary clock value and keeps the schedule draft", async () => {
    const { getForm, onSubmit } = renderDrawer();
    fireEvent.click(await screen.findByText("09:00"));
    const input = await screen.findByTestId("time-picker");
    fireEvent.change(input, { target: { value: "0" } });
    fireEvent.keyDown(input, { key: "Escape" });
    expect(getForm().getFieldValue("cronTime").format("HH:mm")).toBe("09:00");
    expect(onSubmit).not.toHaveBeenCalled();
  });
  it("keeps the active schedule and delivery in the summary without claiming a server run", async () => {
    const { getForm } = renderDrawer();
    act(() =>
      getForm().setFieldsValue({
        cronType: "monthly",
        cronMonthDay: 31,
        dispatch: {
          channel: "telegram",
          target: { user_id: "person", session_id: "session" },
        },
      }),
    );
    const live = document.querySelector('[aria-live="polite"]')!;
    expect(live).toHaveTextContent("cronJobs.editor.skip");
    expect(live).toHaveTextContent("channels.channelNames.telegram · session");
    expect(live).not.toHaveTextContent("person /");
    expect(live).not.toHaveTextContent("cronJobs.nextRun");
    act(() => getForm().setFieldValue(["dispatch", "silent"], true));
    expect(live).toHaveTextContent("cronJobs.editor.silent");
    expect(live).not.toHaveTextContent("session");
  });
  it("keeps exact limits beyond the initial slider range and omits defaults", async () => {
    const { getForm } = renderDrawer();
    const toggle = screen
      .getByText("cronJobs.editor.advanced")
      .closest("button")!;
    expect(toggle).not.toHaveTextContent("120");
    act(() =>
      getForm().setFieldsValue({
        runtime: { timeout_seconds: 4800, misfire_grace_seconds: 7200 },
      }),
    );
    expect(toggle).toHaveTextContent("4800");
    expect(toggle).toHaveTextContent("7200");
    fireEvent.click(toggle);
    const fields = screen.getAllByRole("spinbutton");
    expect(fields.map((el) => el.getAttribute("aria-valuenow"))).toEqual([
      "4800",
      "7200",
    ]);
    fireEvent.click(screen.getAllByLabelText("common.increase")[0]);
    expect(getForm().getFieldValue(["runtime", "timeout_seconds"])).toBe(4801);
  });
});
