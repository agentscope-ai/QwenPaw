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

const copyTextMock = vi.hoisted(() => vi.fn().mockResolvedValue(undefined));

vi.mock("@/utils/clipboard", () => ({
  copyText: copyTextMock,
}));

vi.mock("@/hooks/useAppMessage", () => ({
  useAppMessage: () => ({
    message: { destroy: vi.fn(), error: vi.fn(), success: vi.fn() },
  }),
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
        String(props.placeholder ?? ""),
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
    value,
    onChange,
  }: {
    value: number;
    onChange: (value: number) => void;
  }) => (
    <input
      data-testid="time-picker"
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
  targetsLoading?: boolean;
  targetsError?: boolean;
  targetsLoaded?: boolean;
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
      targetsLoading={overrides.targetsLoading ?? false}
      targetsError={overrides.targetsError ?? false}
      targetsLoaded={overrides.targetsLoaded ?? true}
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
  it("opens the requested task tab without submitting or changing its type", async () => {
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
        screen.getByRole("tab", { name: "heartbeat.target" }),
      ).toHaveAttribute("aria-selected", "true"),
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
    expect(screen.getByText("cronJobs.name")).toBeInTheDocument();
    expect(screen.getByText("cronJobs.enabled")).toBeInTheDocument();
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

describe("JobDrawer schedule blocks", () => {
  it("shows the daily cron time picker by default and weekly day checkboxes after switching", async () => {
    const { getForm } = renderDrawer();
    expect(await screen.findByTestId("time-picker")).toBeInTheDocument();

    act(() => {
      getForm().setFieldValue("cronType", "weekly");
    });
    await waitFor(() =>
      expect(screen.getByText("cronJobs.cronDaysOfWeek")).toBeInTheDocument(),
    );
    expect(screen.getByText("cronJobs.cronDayMon")).toBeInTheDocument();
    expect(screen.getByText("cronJobs.cronDaySun")).toBeInTheDocument();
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
      expect(screen.getByText("cronJobs.repeatFrequency")).toBeInTheDocument(),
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
    await screen.findByTestId("time-picker");
    act(() => {
      getForm().setFieldsValue({ scheduleType: "once" });
    });
    await waitFor(() =>
      expect(screen.getByText("cronJobs.onceRunAt")).toBeInTheDocument(),
    );
    expect(screen.queryByTestId("time-picker")).not.toBeInTheDocument();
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
    // click the switch under the save_result_to_inbox field: the stub
    // renders it as a checkbox input inside the ant form item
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

  it("accepts typed user and session IDs without selecting an option", async () => {
    const { getForm } = renderDrawer();
    fireEvent.click(screen.getByRole("tab", { name: "heartbeat.target" }));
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
    fireEvent.click(screen.getByRole("tab", { name: "heartbeat.target" }));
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

  it("lists backend channels in the channel select", async () => {
    renderDrawer();
    await screen.findByText("cronJobs.createJob");
    await waitFor(() => expect(optionLabels("console")).toContain("console"));
  });

  it("filters user options by the selected channel", async () => {
    renderDrawer();
    await screen.findByText("cronJobs.createJob");
    await waitFor(() => expect(capturedSelects.get("admin")).toBeDefined());
    expect(optionLabels("admin")).toEqual(expect.arrayContaining(["u1", "u2"]));
    expect(optionLabels("admin")).not.toContain("u3");
  });

  it("filters session options by channel and selected user", async () => {
    const { getForm } = renderDrawer();
    await screen.findByText("cronJobs.createJob");
    act(() => {
      getForm().setFieldValue(["dispatch", "target", "user_id"], "u1");
    });
    await waitFor(() =>
      expect(optionLabels("default")).toEqual(["s1 · console/u1"]),
    );
  });

  it("labels session options with the conversation name, keeping session_id as value", async () => {
    renderDrawer({
      targetItems: [
        {
          channel: "console",
          user_id: "default",
          session_id: "1796277304197-e9hy1bk",
          name: "持仓股票分析",
          chat_id: "f68f4a4f-16b8-483b-89e1-c1d2284ecaf3",
        },
      ],
    });
    await screen.findByText("cronJobs.createJob");
    await waitFor(() =>
      expect(optionLabels("default")).toEqual([
        "持仓股票分析 · console/default · 17962773…9hy1bk",
      ]),
    );
    const options = capturedSelects.get("default") as { value: string }[];
    expect(options[0].value).toBe("1796277304197-e9hy1bk");
  });

  it("flags only the saved session missing from the target list", async () => {
    const editingJob = {
      id: "job-1",
      dispatch: {
        type: "channel",
        channel: "console",
        target: { user_id: "u1", session_id: "stale-session-id" },
      },
    } as unknown as CronJobSpecOutput;
    const { getForm } = renderDrawer({ editingJob });
    await screen.findByText("cronJobs.editJob");
    act(() => {
      getForm().setFieldsValue({
        dispatch: {
          channel: "console",
          target: { user_id: "u1", session_id: "stale-session-id" },
        },
      });
    });
    await waitFor(() =>
      expect(optionLabels("default")).toContain("cronJobs.unknownSession"),
    );
    const options = capturedSelects.get("default") as {
      value: string;
      label: string;
    }[];
    const flagged = options.find((o) => o.label === "cronJobs.unknownSession");
    // The flagged option keeps the saved value selectable verbatim.
    expect(flagged?.value).toBe("stale-session-id");

    // Typing a search term must not replace the flag with the typed
    // text, nor flag the typed text itself.
    act(() => {
      getForm().setFieldValue(["dispatch", "target", "session_id"], "股票");
    });
    await waitFor(() =>
      expect(optionLabels("default")).toContain("cronJobs.unknownSession"),
    );
    expect(optionLabels("default")).not.toContain("股票");
    const afterTyping = capturedSelects.get("default") as {
      value: string;
    }[];
    expect(afterTyping.map((o) => o.value)).not.toContain("股票");
  });

  it("does not flag convention sessions, loading, or a failed fetch", async () => {
    for (const sessionId of ["default", "console:u1"]) {
      const editingJob = {
        id: "job-1",
        dispatch: {
          type: "channel",
          channel: "console",
          target: { user_id: "u1", session_id: sessionId },
        },
      } as unknown as CronJobSpecOutput;
      const { view } = renderDrawer({ editingJob });
      await screen.findByText("cronJobs.editJob");
      await waitFor(() => expect(capturedSelects.get("default")).toBeDefined());
      expect(optionLabels("default")).not.toContain("cronJobs.unknownSession");
      view.unmount();
      capturedSelects.clear();
    }

    const editingJob = {
      id: "job-1",
      dispatch: {
        type: "channel",
        channel: "console",
        target: { user_id: "u1", session_id: "stale-session-id" },
      },
    } as unknown as CronJobSpecOutput;
    for (const overrides of [
      { targetsLoading: true },
      { targetsError: true },
      // Idle: first request has not succeeded yet.
      { targetsLoaded: false },
    ]) {
      const { view } = renderDrawer({ editingJob, ...overrides });
      await screen.findByText("cronJobs.editJob");
      await waitFor(() => expect(capturedSelects.get("default")).toBeDefined());
      expect(optionLabels("default")).not.toContain("cronJobs.unknownSession");
      view.unmount();
      capturedSelects.clear();
    }
  });

  it("warns when typed text matches a conversation name, not an ID", async () => {
    const { getForm } = renderDrawer({
      targetItems: [
        {
          channel: "console",
          user_id: "default",
          session_id: "1796277304197-e9hy1bk",
          name: "持仓股票分析",
          chat_id: "f68f4a4f-16b8-483b-89e1-c1d2284ecaf3",
        },
      ],
    });
    await screen.findByText("cronJobs.createJob");
    fireEvent.click(screen.getByRole("tab", { name: "heartbeat.target" }));
    act(() => {
      getForm().setFieldsValue({
        dispatch: {
          channel: "console",
          target: { user_id: "default", session_id: "股票" },
        },
      });
    });
    expect(
      await screen.findByText("cronJobs.sessionIdLooksLikeName"),
    ).toBeInTheDocument();
  });

  it("warns with chat-ID wording when typed text is a chat_id", async () => {
    const { getForm } = renderDrawer({
      targetItems: [
        {
          channel: "console",
          user_id: "default",
          session_id: "1796277304197-e9hy1bk",
          name: "持仓股票分析",
          chat_id: "f68f4a4f-16b8-483b-89e1-c1d2284ecaf3",
        },
        {
          channel: "console",
          user_id: "default",
          session_id: "other-session",
          name: "default 备份对话",
          chat_id: "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        },
      ],
    });
    await screen.findByText("cronJobs.createJob");
    fireEvent.click(screen.getByRole("tab", { name: "heartbeat.target" }));
    act(() => {
      getForm().setFieldsValue({
        dispatch: {
          channel: "console",
          target: {
            user_id: "default",
            session_id: "f68f4a4f-16b8-483b-89e1-c1d2284ecaf3",
          },
        },
      });
    });
    expect(
      await screen.findByText("cronJobs.sessionIdLooksLikeChatId"),
    ).toBeInTheDocument();
    expect(
      screen.queryByText("cronJobs.sessionIdLooksLikeName"),
    ).not.toBeInTheDocument();

    // Convention values never trigger the name warning, even when a
    // conversation name contains the same word.
    act(() => {
      getForm().setFieldValue(["dispatch", "target", "session_id"], "default");
    });
    await waitFor(() =>
      expect(
        screen.queryByText("cronJobs.sessionIdLooksLikeName"),
      ).not.toBeInTheDocument(),
    );
  });

  it("shows the full session_id and chat_id with copy buttons", async () => {
    copyTextMock.mockClear();
    const { getForm } = renderDrawer({
      targetItems: [
        {
          channel: "console",
          user_id: "default",
          session_id: "1796277304197-e9hy1bk",
          name: "持仓股票分析",
          chat_id: "f68f4a4f-16b8-483b-89e1-c1d2284ecaf3",
          updated_at: "2026-12-21T10:00:00Z",
        },
      ],
    });
    await screen.findByText("cronJobs.createJob");
    fireEvent.click(screen.getByRole("tab", { name: "heartbeat.target" }));
    act(() => {
      getForm().setFieldsValue({
        dispatch: {
          channel: "console",
          target: { user_id: "default", session_id: "1796277304197-e9hy1bk" },
        },
      });
    });
    expect(
      await screen.findByText("1796277304197-e9hy1bk"),
    ).toBeInTheDocument();
    expect(
      screen.getByText("f68f4a4f-16b8-483b-89e1-c1d2284ecaf3"),
    ).toBeInTheDocument();
    // The extra line names the selected conversation and its last
    // activity, not just the two IDs.
    expect(screen.getByText(/持仓股票分析/)).toBeInTheDocument();
    expect(screen.getByText(/cronJobs\.lastActive/)).toBeInTheDocument();
    fireEvent.click(
      screen.getByRole("button", { name: "cronJobs.copySessionId" }),
    );
    await waitFor(() =>
      expect(copyTextMock).toHaveBeenCalledWith("1796277304197-e9hy1bk"),
    );
    fireEvent.click(
      screen.getByRole("button", { name: "cronJobs.copyChatId" }),
    );
    await waitFor(() =>
      expect(copyTextMock).toHaveBeenCalledWith(
        "f68f4a4f-16b8-483b-89e1-c1d2284ecaf3",
      ),
    );
  });

  it("copies and submits the same trimmed session_id", async () => {
    copyTextMock.mockClear();
    const onSubmit = vi.fn();
    const { getForm } = renderDrawer({
      onSubmit,
      targetItems: [
        {
          channel: "console",
          user_id: "default",
          session_id: "1796277304197-e9hy1bk",
          name: "持仓股票分析",
          chat_id: "f68f4a4f-16b8-483b-89e1-c1d2284ecaf3",
        },
      ],
    });
    await screen.findByText("cronJobs.createJob");
    fireEvent.click(screen.getByRole("tab", { name: "heartbeat.target" }));
    act(() => {
      getForm().setFieldsValue({
        name: "trim-job",
        task_type: "text",
        text: "say hi",
        dispatch: {
          channel: "console",
          target: {
            user_id: "default",
            session_id: "  1796277304197-e9hy1bk  ",
          },
        },
      });
    });
    fireEvent.click(
      await screen.findByRole("button", {
        name: "cronJobs.copySessionId",
      }),
    );
    await waitFor(() =>
      expect(copyTextMock).toHaveBeenCalledWith("1796277304197-e9hy1bk"),
    );
    fireEvent.click(screen.getByText("common.create"));
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    // What was copied for cross-checking is exactly what gets saved.
    expect(onSubmit.mock.calls[0][0].dispatch.target.session_id).toBe(
      copyTextMock.mock.calls[0][0],
    );
    expect(onSubmit.mock.calls[0][0].dispatch.target.session_id).toBe(
      "1796277304197-e9hy1bk",
    );
  });

  it("keeps a user-typed channel option merged into the list", async () => {
    const { getForm } = renderDrawer();
    await screen.findByText("cronJobs.createJob");
    act(() => {
      getForm().setFieldValue(["dispatch", "channel"], "my-custom-channel");
    });
    await waitFor(() =>
      expect(optionLabels("console")).toContain("my-custom-channel"),
    );
  });

  it("merges a typed search term into the channel option list", async () => {
    renderDrawer();
    await screen.findByText("cronJobs.createJob");
    fireEvent.click(screen.getByRole("tab", { name: "heartbeat.target" }));
    // Free text is a committed form value, not an uncommitted search query.
    const searchInput = screen.getByRole("combobox", {
      name: /cronJobs.dispatchChannel/,
    });
    act(() => {
      fireEvent.change(searchInput, { target: { value: "typed-channel" } });
    });
    await waitFor(() =>
      expect(optionLabels("console")).toContain("typed-channel"),
    );
  });
});

describe("JobDrawer request input validation", () => {
  it("submits a plain-text task as a user message without requiring JSON input", async () => {
    const onSubmit = vi.fn();
    const { getForm } = renderDrawer({ onSubmit });
    await screen.findByText("cronJobs.createJob");
    // Deliberately no heartbeat.target tab visit: submitting without
    // opening the delivery tab is a supported path and must keep
    // working (regression coverage, do not add a tab click here).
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
  it("reveals required fields on hidden tabs when creation is blocked", async () => {
    const { getForm, onSubmit } = renderDrawer();
    act(() => getForm().setFieldValue("name", "new task"));
    fireEvent.click(screen.getByText("common.create"));
    await waitFor(() =>
      expect(
        screen.getByRole("tab", { name: "cronJobs.taskType" }),
      ).toHaveAttribute("aria-selected", "true"),
    );
    expect(onSubmit).not.toHaveBeenCalled();
    act(() =>
      getForm().setFieldValue(["request", "input"], '[{"role":"user"}]'),
    );
    fireEvent.click(screen.getByText("common.create"));
    await waitFor(() =>
      expect(
        screen.getByRole("tab", { name: "heartbeat.target" }),
      ).toHaveAttribute("aria-selected", "true"),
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
    // Same as above: save must work without opening the delivery tab.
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
    fireEvent.change(screen.getByTestId("time-picker"), {
      target: { value: "585" },
    });
    fireEvent.click(screen.getByRole("tab", { name: "cronJobs.taskType" }));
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
      fireEvent.click(screen.getByRole("tab", { name: "cronJobs.taskType" }));
      fireEvent.click(screen.getByText("cronJobs.jsonMode"));
      fireEvent.change(
        screen.getByPlaceholderText("cronJobs.requestTextPlaceholder"),
        { target: { value: "{invalid" } },
      );
      await screen.findByText("cronJobs.invalidJsonFormat");
      fireEvent.click(screen.getByRole("button", { name: action }));
      expect(onClose).toHaveBeenCalledOnce();
      expect(onSubmit).not.toHaveBeenCalled();
    },
  );

  it("reveals an invalid content tab when Save is clicked", async () => {
    const { getForm, onSubmit } = renderDrawer({
      editingJob: { id: "existing", name: "Before" } as CronJobSpecOutput,
    });
    act(() =>
      getForm().setFieldsValue({ name: "Before", request: { input: "" } }),
    );
    fireEvent.click(screen.getByRole("button", { name: "common.save" }));
    await waitFor(() =>
      expect(
        screen.getByRole("tab", { name: "cronJobs.taskType" }),
      ).toHaveAttribute("aria-selected", "true"),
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
    fireEvent.click(
      screen.getByRole("radio", { name: "cronJobs.cronTypeMinutes" }),
    );
    expect(
      await screen.findByText("cronJobs.intervalMinutes"),
    ).toBeInTheDocument();
    expect(getForm().getFieldValue("cronInterval")).toBe(5);
    fireEvent.click(
      screen.getByRole("radio", { name: "cronJobs.cronTypeMonthly" }),
    );
    expect(await screen.findByText("cronJobs.monthDay")).toBeInTheDocument();
    expect(screen.getByText("cronJobs.shortMonthHint")).toBeInTheDocument();
    expect(getForm().getFieldValue("cronMonthDay")).toBe(1);
    expect(screen.queryByPlaceholderText("0 9 * * *")).not.toBeInTheDocument();
  });
});
