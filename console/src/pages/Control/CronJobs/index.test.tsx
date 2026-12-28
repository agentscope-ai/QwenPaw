import type { ComponentProps } from "react";
import type {
  createColumns,
  JobDrawer,
  TemplatePickerModal,
} from "./components";
// These regression cases deliberately pass incomplete data to captured handlers.
type CapturedCallbacks<T> = {
  [K in keyof T]: T[K] extends (...args: never[]) => unknown
    ? (...args: unknown[]) => unknown
    : T[K];
};
type Handlers = CapturedCallbacks<Parameters<typeof createColumns>[0]>;
type DrawerProps = CapturedCallbacks<ComponentProps<typeof JobDrawer>>;
type TemplateProps = ComponentProps<typeof TemplatePickerModal>;
// @vitest-environment jsdom
/**
 * CronJobsPage render tests — regression family: cron scheduling
 * (bug_insights retro P1 SC-CRN-002 heartbeat/misfire).
 * Covers list/calendar/mobile views, schedule filtering, one-time job
 * calendar expansion (timezone repeat logic) and execution history.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { screen, fireEvent, waitFor, act } from "@testing-library/react";
import { renderWithProviders } from "@/test/common_setup";
import dayjs from "dayjs";

// ---- Hoisted mocks ---------------------------------------------------------

const mockUseCronJobs = vi.hoisted(() => vi.fn());
const mockApi = vi.hoisted(() => ({
  getUserTimezone: vi.fn(),
  listCronDispatchTargets: vi.fn(),
  listChats: vi.fn(),
  getCronJobHistory: vi.fn(),
  getCronJobState: vi.fn(),
}));
// Capture what the page passes to its child components so tests can
// drive the handlers (table column actions, drawer submit, template use).
const mockForm = vi.hoisted(() => ({
  resetFields: vi.fn(),
  setFieldsValue: vi.fn(),
}));
const mockConfirm = vi.hoisted(() => vi.fn());
const capturedColumns = vi.hoisted<{ handlers: Handlers | null }>(() => ({
  handlers: null,
}));
const capturedDrawer = vi.hoisted<{ props: DrawerProps | null }>(() => ({
  props: null,
}));
const capturedTemplate = vi.hoisted<{ props: TemplateProps | null }>(() => ({
  props: null,
}));
const drawerSubmitValues = vi.hoisted<{ value: Record<string, unknown> }>(
  () => ({ value: {} }),
);
const templateValues = vi.hoisted<{ value: Record<string, unknown> }>(() => ({
  value: {},
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key}:${JSON.stringify(opts)}` : key,
    i18n: { language: "en" },
  }),
}));

vi.mock("../../../api", () => ({
  default: mockApi,
}));

vi.mock("./components", () => ({
  createColumns: (handlers: Handlers) => {
    capturedColumns.handlers = handlers;
    return [];
  },
  JobDrawer: (props: DrawerProps) => {
    capturedDrawer.props = props;
    return props.open ? <div data-testid="job-drawer" /> : null;
  },
  TemplatePickerModal: (props: TemplateProps) => {
    capturedTemplate.props = props;
    return props.open ? <div data-testid="template-modal" /> : null;
  },
  useCronJobs: () => mockUseCronJobs(),
  DEFAULT_FORM_VALUES: { schedule: { type: "cron" } },
}));

vi.mock("@ant-design/icons", () => ({
  CalendarOutlined: () => <span data-testid="icon-calendar" />,
  LeftOutlined: () => <span data-testid="icon-left" />,
  RightOutlined: () => <span data-testid="icon-right" />,
  UnorderedListOutlined: () => <span data-testid="icon-list" />,
  MoreOutlined: () => <span data-testid="icon-more" />,
}));

// design-mock lacks Table/Card/Select/Popover; provide render stubs
vi.mock("@agentscope-ai/design", async () => {
  const actual = await vi.importActual<object>("@agentscope-ai/design");
  return {
    ...actual,
    Table: ({ dataSource = [] }: { dataSource?: unknown[] }) => (
      <div data-testid="cron-table">{`rows:${dataSource.length}`}</div>
    ),
    Card: ({ children }: { children?: React.ReactNode }) => (
      <div data-testid="cron-card">{children}</div>
    ),
    Select: ({
      onChange,
      options = [],
      value,
    }: {
      onChange?: (v: string) => void;
      options?: { label: string; value: string }[];
      value?: string;
    }) => (
      <select
        data-testid="schedule-filter"
        value={value}
        onChange={(e) => onChange?.(e.target.value)}
      >
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>
    ),
    Popover: ({
      children,
      content,
      open,
      onOpenChange,
    }: {
      children?: React.ReactNode;
      content?: React.ReactNode;
      open?: boolean;
      onOpenChange?: (open: boolean) => void;
    }) => (
      <>
        <div onClick={() => onOpenChange?.(!open)}>{children}</div>
        {open && content}
      </>
    ),
    Form: Object.assign(
      ({ children }: { children?: React.ReactNode }) => <form>{children}</form>,
      { useForm: () => [mockForm] },
    ),
    Modal: Object.assign(
      ({ children, title }: { children?: React.ReactNode; title?: string }) => (
        <div data-testid="cron-modal" data-title={title}>
          {children}
        </div>
      ),
      { confirm: mockConfirm, error: vi.fn(), warning: vi.fn() },
    ),
    Dropdown: (await vi.importActual<typeof import("antd")>("antd")).Dropdown,
    Button: ({
      children,
      onClick,
      "aria-label": label,
    }: ComponentProps<"button">) => (
      <button aria-label={label} onClick={onClick}>
        {children}
      </button>
    ),
  };
});

import CronJobsPage from "./index";

// ---- Fixtures --------------------------------------------------------------

const recurringJob = {
  id: "job-1",
  name: "Daily Report",
  enabled: true,
  schedule: { type: "cron", cron: "0 9 * * *" },
  task_type: "text",
  text: "Generate report",
};

const oneTimeJob = {
  id: "job-2",
  name: "Once Task",
  enabled: true,
  schedule: {
    type: "once",
    run_at: dayjs().add(1, "day").format("YYYY-MM-DDTHH:mm:ss"),
    timezone: "UTC",
  },
  task_type: "text",
  text: "One shot",
};

const repeatingJob = {
  id: "job-3",
  name: "Repeat Every 3 Days",
  enabled: false,
  schedule: {
    type: "once",
    run_at: dayjs().subtract(6, "day").format("YYYY-MM-DDTHH:mm:ss"),
    timezone: "UTC",
    repeat_every_days: 3,
    repeat_end_type: "count",
    repeat_count: 5,
  },
  task_type: "text",
  text: "Repeat",
};

function mockHookReturn(overrides: Record<string, unknown> = {}) {
  mockUseCronJobs.mockReturnValue({
    jobs: [],
    loading: false,
    createJob: vi.fn().mockResolvedValue(undefined),
    updateJob: vi.fn().mockResolvedValue(undefined),
    deleteJob: vi.fn().mockResolvedValue(undefined),
    toggleEnabled: vi.fn(),
    executeNow: vi.fn(),
    ...overrides,
  });
}

beforeEach(() => {
  mockApi.getUserTimezone.mockResolvedValue({ timezone: "UTC" });
  mockApi.listChats.mockClear().mockResolvedValue([]);
  mockApi.listCronDispatchTargets.mockResolvedValue({
    items: [],
    channels: ["console"],
  });
  mockApi.getCronJobHistory.mockResolvedValue([]);
  capturedColumns.handlers = null;
  capturedDrawer.props = null;
  capturedTemplate.props = null;
  drawerSubmitValues.value = {};
  templateValues.value = {};
  mockForm.resetFields.mockClear();
  mockForm.setFieldsValue.mockClear();
  mockConfirm.mockClear();
});

// matchMedia is read once on mount to pick the mobile layout. Restore the
// default desktop stub after every test so mobile-mode tests cannot leak
// into later ones.
function setMatchMedia(matches: boolean) {
  (window as unknown as { matchMedia: unknown }).matchMedia = vi.fn(
    (query: string) => ({
      matches,
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }),
  );
}

afterEach(() => {
  setMatchMedia(false);
  vi.restoreAllMocks();
});

// ---- Tests -----------------------------------------------------------------

describe("CronJobsPage", () => {
  it("renders the list view with an empty table", async () => {
    mockHookReturn();
    renderWithProviders(<CronJobsPage />);
    await waitFor(() => {
      expect(screen.getByTestId("cron-table")).toBeTruthy();
    });
    expect(screen.getByTestId("cron-table").textContent).toBe("rows:0");
  });

  it("renders recurring jobs into the table", async () => {
    mockHookReturn({ jobs: [recurringJob] });
    renderWithProviders(<CronJobsPage />);
    await waitFor(() => {
      expect(screen.getByTestId("cron-table").textContent).toBe("rows:1");
    });
  });

  it("switches to the calendar view and shows once-job events", async () => {
    mockHookReturn({ jobs: [oneTimeJob] });
    renderWithProviders(<CronJobsPage />);
    await waitFor(() => {
      expect(screen.getByTitle("cronJobs.calendarView")).toBeTruthy();
    });
    fireEvent.click(screen.getByTitle("cronJobs.calendarView"));
    // Calendar renders 42 day cells; the once-job appears as an event chip
    await waitFor(() => {
      expect(screen.getByText(/Once Task/)).toBeTruthy();
    });
  });

  it("renders repeating once-jobs across the month with count limits", async () => {
    mockHookReturn({ jobs: [repeatingJob] });
    renderWithProviders(<CronJobsPage />);
    fireEvent.click(screen.getByTitle("cronJobs.calendarView"));
    // repeat_every_days=3 starting 6 days ago with count=5 yields events
    await waitFor(() => {
      const chips = screen.getAllByText(/Repeat Every 3 Days/);
      expect(chips.length).toBeGreaterThan(0);
    });
  });

  it("avoids a duplicate day hint when the compact calendar is empty", () => {
    setMatchMedia(true);
    mockHookReturn({ jobs: [recurringJob] });
    renderWithProviders(<CronJobsPage />);
    fireEvent.click(screen.getByTitle("cronJobs.calendarView"));
    expect(screen.getByText("cronJobs.calendarEmptyHint")).toBeTruthy();
    expect(
      screen.getByText('cronJobs.surfaces.count:{"count":0}'),
    ).toBeTruthy();
    expect(screen.queryByText("cronJobs.surfaces.emptyDay")).toBeNull();
  });

  it("shows the calendar empty hint when there are no one-time jobs", async () => {
    mockHookReturn({ jobs: [recurringJob] });
    renderWithProviders(<CronJobsPage />);
    fireEvent.click(screen.getByTitle("cronJobs.calendarView"));
    await waitFor(() => {
      const hint = screen.getByText("cronJobs.calendarEmptyHint");
      const grid = hint.parentElement!;
      expect(grid.children[7]).toBe(hint);
      expect(grid.querySelectorAll("[data-day]")).toHaveLength(42);
      const firstDay = grid.querySelector("[data-day]")!;
      expect(hint.compareDocumentPosition(firstDay)).toBe(
        Node.DOCUMENT_POSITION_FOLLOWING,
      );
    });
  });

  it.each([false, true])(
    "retains the browsed date when timezone resolves (focus moved: %s)",
    async (moved) => {
      let resolve!: (value: { timezone: string }) => void;
      mockApi.getUserTimezone.mockReturnValue(
        new Promise((r) => {
          resolve = r;
        }),
      );
      mockHookReturn({ jobs: [] });
      const { container } = renderWithProviders(<CronJobsPage />);
      const view = screen.getByTitle("cronJobs.calendarView");
      fireEvent.click(view);
      const active = () =>
        container.querySelector<HTMLButtonElement>(
          'button[data-day][aria-pressed="true"]',
        )!;
      const origin = active();
      origin.focus();
      for (let i = 0; i < 10; i++)
        fireEvent.keyDown(active(), { key: "ArrowDown" });
      const chosen = active();
      expect(chosen.dataset.day).toBe(
        dayjs.utc(origin.dataset.day).add(70, "day").format("YYYY-MM-DD"),
      );
      const target = moved
        ? container.querySelector<HTMLButtonElement>("button:not([data-day])")!
        : chosen;
      if (moved) target.focus();
      await act(async () => resolve({ timezone: "Asia/Shanghai" }));
      expect(container.textContent).toContain("Asia/Shanghai");
      expect(active()).toBe(chosen);
      expect(document.activeElement).toBe(target);
      expect(
        container.querySelectorAll('button[data-day][tabindex="0"]'),
      ).toHaveLength(1);
    },
  );

  it.each([false, true])(
    "follows local New Year only until a day is chosen (clicked: %s)",
    async (clicked) => {
      vi.useFakeTimers({ toFake: ["Date"] });
      try {
        vi.setSystemTime(new Date("2026-12-31T20:00:00Z"));
        let resolve!: (value: { timezone: string }) => void;
        mockApi.getUserTimezone.mockReturnValue(
          new Promise((r) => {
            resolve = r;
          }),
        );
        mockHookReturn({
          jobs: [
            {
              ...oneTimeJob,
              schedule: {
                ...oneTimeJob.schedule,
                run_at: "2026-12-31T20:00:00Z",
              },
            },
          ],
        });
        const { container } = renderWithProviders(<CronJobsPage />);
        fireEvent.click(screen.getByTitle("cronJobs.calendarView"));
        const grid = () => container.querySelectorAll("button[data-day]");
        const first = grid()[0].getAttribute("data-day");
        if (clicked)
          fireEvent.click(container.querySelector('[data-day="2026-12-12"]')!);
        await act(async () => resolve({ timezone: "Asia/Shanghai" }));
        expect(grid()).toHaveLength(42);
        expect(grid()[0].getAttribute("data-day") === first).toBe(clicked);
        expect(
          container
            .querySelector('button[aria-pressed="true"][data-day]')
            ?.getAttribute("data-day"),
        ).toBe(clicked ? "2026-12-12" : "2027-01-01");
        expect(
          container.querySelector('[data-day="2027-01-01"] time')?.textContent,
        ).toBe("04:00");
      } finally {
        vi.useRealTimers();
      }
    },
  );

  it.each([
    ["2026-03-07", "2026-03-08", "2026-03-09"],
    ["2026-10-31", "2026-11-01", "2026-11-02"],
  ])(
    "keeps UTC repetitions on consecutive local dates across DST from %s",
    async (start, change, end) => {
      vi.useFakeTimers({ toFake: ["Date"] });
      try {
        // A Sunday-first November grid starts on Nov 1 and excludes Oct 31.
        vi.setSystemTime(new Date(start + "T12:00:00Z"));
        mockApi.getUserTimezone.mockResolvedValue({
          timezone: "America/New_York",
        });
        mockHookReturn({
          jobs: [
            {
              ...repeatingJob,
              schedule: {
                ...repeatingJob.schedule,
                run_at: start + "T12:00:00Z",
                timezone: "UTC",
                repeat_every_days: 1,
                repeat_end_type: "count",
                repeat_count: 3,
              },
            },
          ],
        });
        const { container } = renderWithProviders(<CronJobsPage />);
        fireEvent.click(screen.getByTitle("cronJobs.calendarView"));
        await act(async () => {
          await Promise.resolve();
        });
        const cells = container.querySelectorAll("button[data-day]");
        expect(
          new Set(Array.from(cells, (el) => el.getAttribute("data-day"))).size,
        ).toBe(42);
        expect(Array.from(cells, (el) => el.getAttribute("data-day"))).toEqual(
          expect.arrayContaining([start, change, end]),
        );
        const times = [start, change, end].map(
          (d) =>
            container.querySelector('[data-day="' + d + '"] time')?.textContent,
        );
        expect(times).toEqual(
          change === "2026-03-08"
            ? ["07:00", "08:00", "08:00"]
            : ["08:00", "07:00", "07:00"],
        );
      } finally {
        vi.useRealTimers();
      }
    },
  );

  it.each([false, true])(
    "preserves Tab ownership across a late month boundary (moved: %s)",
    async (moved) => {
      vi.useFakeTimers({ toFake: ["Date"] });
      try {
        vi.setSystemTime(new Date("2026-10-31T20:00:00Z"));
        let resolve!: (value: { timezone: string }) => void;
        mockApi.getUserTimezone.mockReturnValue(
          new Promise((r) => {
            resolve = r;
          }),
        );
        mockHookReturn({ jobs: [oneTimeJob] });
        const { container } = renderWithProviders(<CronJobsPage />);
        const view = screen.getByTitle("cronJobs.calendarView");
        fireEvent.click(view);
        const before = container.querySelector<HTMLButtonElement>(
          '[data-day="2026-10-31"]',
        )!;
        before.focus();
        expect(document.activeElement).toBe(before);
        if (moved) view.focus();
        await act(async () => {
          resolve({ timezone: "Asia/Shanghai" });
        });
        expect(before.isConnected).toBe(false);
        const after = container.querySelector('[data-day="2026-11-01"]');
        expect(after?.getAttribute("aria-pressed")).toBe("true");
        expect(document.activeElement === (moved ? view : after)).toBe(true);
      } finally {
        vi.useRealTimers();
      }
    },
  );

  it.each(["empty", "remaining", "moved"])(
    "handles removal of the focused agenda item on timezone arrival (%s)",
    async (scenario) => {
      setMatchMedia(true);
      let resolve!: (value: { timezone: string }) => void;
      mockApi.getUserTimezone.mockReturnValue(
        new Promise((r) => {
          resolve = r;
        }),
      );
      const date = dayjs.utc().format("YYYY-MM-DD");
      const job = (id: string, hour: string) => ({
        ...oneTimeJob,
        id,
        schedule: {
          ...oneTimeJob.schedule,
          run_at: date + "T" + hour + ":00:00Z",
        },
      });
      mockHookReturn({
        jobs: [
          job("late", "20"),
          ...(scenario === "remaining" ? [job("early", "06")] : []),
        ],
      });
      const { container } = renderWithProviders(<CronJobsPage />);
      fireEvent.click(screen.getByTitle("cronJobs.calendarView"));
      const day = container.querySelector<HTMLButtonElement>(
        '[data-day="' + date + '"]',
      )!;
      fireEvent.click(day);
      const late =
        container.querySelector<HTMLButtonElement>('[data-job="late"]')!;
      late.focus();
      expect(document.activeElement).toBe(late);
      const outside = container.querySelector<HTMLButtonElement>(
        "button:not([data-day])",
      )!;
      if (scenario === "moved") outside.focus();
      await act(async () => resolve({ timezone: "Asia/Shanghai" }));
      expect(late.isConnected).toBe(false);
      expect(day.getAttribute("aria-pressed")).toBe("true");
      const expected =
        scenario === "moved"
          ? outside
          : scenario === "remaining"
          ? container.querySelector('[data-job="early"]')
          : day;
      expect(document.activeElement).toBe(expected);
    },
  );

  it("navigates calendar months forward and backward", async () => {
    mockHookReturn({ jobs: [] });
    renderWithProviders(<CronJobsPage />);
    fireEvent.click(screen.getByTitle("cronJobs.calendarView"));
    const firstDay = () =>
      document.querySelector("[data-day]")?.getAttribute("data-day");
    const start = firstDay();
    expect(start).toBeTruthy();
    fireEvent.click(screen.getByLabelText("cronJobs.previousMonth"));
    expect(firstDay()).not.toBe(start);
    fireEvent.click(screen.getByLabelText("cronJobs.nextMonth"));
    expect(firstDay()).toBe(start);
    expect(screen.getByTestId("cron-card")).toBeTruthy();
  });

  it("opens the create drawer from the create button", async () => {
    mockHookReturn();
    renderWithProviders(<CronJobsPage />);
    const createBtn = screen
      .getAllByRole("button")
      .find((b) => b.textContent?.includes("cronJobs.createJob"));
    expect(createBtn).toBeTruthy();
    fireEvent.click(createBtn!);
    await waitFor(() => {
      expect(screen.getByTestId("job-drawer")).toBeTruthy();
    });
  });

  it("opens the template picker modal", async () => {
    mockHookReturn();
    renderWithProviders(<CronJobsPage />);
    const templateBtn = screen
      .getAllByRole("button")
      .find((b) => b.textContent?.includes("cronJobs.createFromTemplate"));
    fireEvent.click(templateBtn!);
    await waitFor(() => {
      expect(screen.getByTestId("template-modal")).toBeTruthy();
    });
  });

  it("keeps desktop confirmation when the host requires compact rows", async () => {
    let resize!: (width: number) => void;
    vi.stubGlobal(
      "ResizeObserver",
      class {
        private callback: ResizeObserverCallback;
        constructor(callback: ResizeObserverCallback) {
          this.callback = callback;
        }
        observe(target: Element) {
          if (!target.querySelector("[aria-pressed]")) return;
          resize = (width) =>
            this.callback(
              [{ contentRect: { width } } as ResizeObserverEntry],
              this,
            );
        }
        unobserve() {}
        disconnect() {}
      },
    );
    try {
      const executeNow = vi.fn().mockResolvedValue(true);
      mockHookReturn({
        jobs: [{ ...recurringJob, dispatch: { channel: "console" } }],
        executeNow,
      });
      renderWithProviders(<CronJobsPage />);
      act(() => resize(841));
      expect(
        screen.getByRole("button", {
          name: "Daily Report · cronJobs.executionHistory",
        }),
      ).toBeTruthy();
      fireEvent.click(
        screen.getByRole("button", { name: "Daily Report · cronJobs.action" }),
      );
      expect(
        await screen.findByRole("menuitem", { name: "cronJobs.edit" }),
      ).toBeTruthy();
      expect(
        screen.queryByRole("menuitem", { name: "cronJobs.executionHistory" }),
      ).toBeNull();
      fireEvent.keyDown(screen.getByRole("menu"), {
        key: "Escape",
        keyCode: 27,
      });
      fireEvent.click(
        screen.getByRole("button", {
          name: "Daily Report · cronJobs.executeNow",
        }),
      );
      expect(executeNow).not.toHaveBeenCalled();
      fireEvent.click(await screen.findByText("cronJobs.executeNowConfirm"));
      expect(executeNow).toHaveBeenCalledWith("job-1");
      act(() => resize(842));
      expect(screen.getByTestId("cron-table")).toBeTruthy();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("renders the mobile card list when the viewport is narrow", async () => {
    setMatchMedia(true);
    mockHookReturn({ jobs: [recurringJob, oneTimeJob] });
    renderWithProviders(<CronJobsPage />);
    // Mobile cards keep each task independently operable.
    await waitFor(() => {
      expect(screen.getByText("Daily Report")).toBeTruthy();
      expect(screen.getByText("Once Task")).toBeTruthy();
    });
  });

  it("loads and displays execution history with error expansion", async () => {
    const longError = Array.from({ length: 10 }, (_, i) => `line ${i}`).join(
      "\n",
    );
    mockApi.getCronJobHistory.mockResolvedValue([
      {
        run_at: "2026-08-27T09:00:00Z",
        status: "success",
        trigger: "scheduled",
      },
      {
        run_at: "2026-08-27T10:00:00Z",
        status: "failed",
        trigger: "manual",
        error: longError,
      },
    ]);
    mockHookReturn({ jobs: [recurringJob] });
    renderWithProviders(<CronJobsPage />);

    // Drive the real handler captured from createColumns
    await waitFor(() => expect(capturedColumns.handlers).toBeTruthy());
    await act(async () => {
      await capturedColumns.handlers!.onViewHistory(recurringJob);
    });

    expect(mockApi.getCronJobHistory).toHaveBeenCalledWith("job-1");
    // All four status labels and both trigger labels render
    expect(screen.getByText("cronJobs.historyStatusSuccess")).toBeTruthy();
    expect(screen.getByText("cronJobs.historyStatusFailed")).toBeTruthy();
    expect(screen.getByText("cronJobs.historyTriggerScheduled")).toBeTruthy();
    expect(screen.getByText("cronJobs.historyTriggerManual")).toBeTruthy();
    // The long error shows a collapsed preview with an expand toggle
    const expandBtn = screen.getByText("cronJobs.historyExpand");
    fireEvent.click(expandBtn);
    expect(screen.getByText("cronJobs.historyCollapse")).toBeTruthy();
    fireEvent.click(screen.getByText("cronJobs.historyCollapse"));
    expect(screen.getByText("cronJobs.historyExpand")).toBeTruthy();
  });

  it("groups by user date and orders records without mixing up status or trigger", async () => {
    mockApi.getUserTimezone.mockResolvedValue({ timezone: "Asia/Shanghai" });
    mockApi.getCronJobHistory.mockResolvedValue([
      {
        run_at: "2026-12-21T15:59:00Z",
        status: "skipped",
        trigger: "scheduled",
      },
      {
        run_at: "2026-12-21T16:00:00Z",
        status: "deferred",
        trigger: "external",
      },
      { run_at: "2026-12-22T01:30:00Z", status: "running", trigger: "manual" },
    ]);
    mockHookReturn({ jobs: [recurringJob] });
    renderWithProviders(<CronJobsPage />);
    await waitFor(() => expect(capturedColumns.handlers).toBeTruthy());
    await act(async () => {
      await capturedColumns.handlers!.onViewHistory(recurringJob);
    });
    const rows = screen.getByText("09:30:00").closest('[role="region"]')!;
    expect(rows.querySelectorAll("h3")).toHaveLength(2);
    expect(
      Array.from(rows.querySelectorAll("time")).map((x) => x.textContent),
    ).toEqual(["09:30:00", "00:00:00", "23:59:00"]);
    expect(screen.getByText("00:00:00").parentElement?.textContent).toMatch(
      /external.*deferred/,
    );
    expect(screen.getByText("23:59:00").parentElement?.textContent).toContain(
      "cronJobs.surfaces.skipped",
    );
  });

  it("shows the history empty state and tolerates fetch failures", async () => {
    mockApi.getCronJobHistory.mockRejectedValue(new Error("no history"));
    const consoleSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    mockHookReturn({ jobs: [recurringJob] });
    renderWithProviders(<CronJobsPage />);
    await waitFor(() => expect(capturedColumns.handlers).toBeTruthy());

    await act(async () => {
      await capturedColumns.handlers!.onViewHistory(recurringJob);
    });

    expect(screen.getByText("cronJobs.readFailed")).toBeTruthy();
    expect(screen.queryByText("cronJobs.historyEmpty")).toBeNull();
    mockApi.getCronJobHistory.mockResolvedValueOnce([]);
    fireEvent.click(screen.getByText("common.retry"));
    expect(await screen.findByText("cronJobs.historyEmpty")).toBeTruthy();
    expect(document.activeElement).toBe(
      screen.getByRole("region", { name: "cronJobs.executionHistory" }),
    );
    expect(mockApi.getCronJobHistory).toHaveBeenLastCalledWith(recurringJob.id);
    expect(consoleSpy).toHaveBeenCalled();
    consoleSpy.mockRestore();
  });

  it("renders running/cancelled statuses without error blocks", async () => {
    mockApi.getCronJobHistory.mockResolvedValue([
      {
        run_at: "2026-08-27T11:00:00Z",
        status: "running",
        trigger: "scheduled",
      },
      {
        run_at: "2026-08-27T12:00:00Z",
        status: "cancelled",
        trigger: "manual",
        error: "short",
      },
    ]);
    mockHookReturn({ jobs: [recurringJob] });
    renderWithProviders(<CronJobsPage />);
    await waitFor(() => expect(capturedColumns.handlers).toBeTruthy());

    await act(async () => {
      await capturedColumns.handlers!.onViewHistory(recurringJob);
    });

    expect(screen.getByText("cronJobs.historyStatusRunning")).toBeTruthy();
    expect(screen.getByText("cronJobs.historyStatusCancelled")).toBeTruthy();
    // Short errors render but offer no expand toggle
    expect(screen.queryByText("cronJobs.historyExpand")).toBeNull();
  });
});

// ---------------------------------------------------------------------------
// Column handlers: edit / delete / toggle / execute-now
// ---------------------------------------------------------------------------
describe("CronJobsPage column handlers", () => {
  async function renderPage(overrides: Record<string, unknown> = {}) {
    mockHookReturn(overrides);
    renderWithProviders(<CronJobsPage />);
    await waitFor(() => expect(capturedColumns.handlers).toBeTruthy());
    return capturedColumns.handlers!;
  }

  it("handleDelete confirms and deletes on accept", async () => {
    const deleteJob = vi.fn().mockResolvedValue(true);
    const handlers = await renderPage({ jobs: [recurringJob], deleteJob });

    act(() => handlers.onDelete("job-1"));
    expect(deleteJob).not.toHaveBeenCalled();
    expect(await screen.findByText("Daily Report")).toBeTruthy();
    fireEvent.click(screen.getByText("confirmation.deleteJob"));
    expect(deleteJob).toHaveBeenCalledWith("job-1");
  });

  it("handleExecuteNow confirms and runs on accept", async () => {
    const executeNow = vi.fn().mockResolvedValue(true);
    const handlers = await renderPage({ jobs: [recurringJob], executeNow });

    act(() => handlers.onExecuteNow(recurringJob));
    expect(executeNow).not.toHaveBeenCalled();
    fireEvent.click(await screen.findByText("cronJobs.executeNowConfirm"));
    expect(executeNow).toHaveBeenCalledWith("job-1");
  });

  it("keeps execution blocked after failed and empty history until the user explicitly checks records", async () => {
    const executeNow = vi.fn().mockResolvedValue(true);
    mockApi.getCronJobHistory
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce([])
      .mockResolvedValueOnce([
        {
          run_at: "2026-12-22T08:00:00Z",
          trigger: "manual",
          status: "running",
        },
      ]);
    const handlers = await renderPage({
      jobs: [recurringJob],
      executeNow,
      uncertain: new Map([["job-1", 123]]),
    });
    await act(async () => handlers.onExecuteNow(recurringJob));
    expect(await screen.findByText("cronJobs.readFailed")).toBeTruthy();
    expect(screen.queryByText("cronJobs.list.checked")).toBeNull();
    fireEvent.click(screen.getByText("common.retry"));
    expect(await screen.findByText("cronJobs.historyEmpty")).toBeTruthy();
    expect(screen.queryByText("cronJobs.list.checked")).toBeNull();
    fireEvent.click(screen.getByText("common.refresh"));
    const proceed = await screen.findByText("cronJobs.list.checked");
    expect(screen.getByText("common.refresh")).toBeTruthy();
    fireEvent.click(proceed);
    expect(await screen.findByText("cronJobs.list.risk")).toBeTruthy();
    expect(executeNow).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("cronJobs.list.again"));
    expect(executeNow).toHaveBeenCalledWith("job-1", true);
  });
  it("prioritizes missing directory and renders the imported instruction without JSON scaffolding", async () => {
    const job = {
      ...recurringJob,
      task_type: "agent",
      request: {
        input: [
          { role: "user", content: [{ type: "text", text: "Archive logs" }] },
        ],
      },
      meta: {
        portability: {
          requires_review: true,
          source_cwd_remote_or_unverified: true,
        },
      },
    };
    const handlers = await renderPage({ jobs: [job] });
    act(() => handlers.onPromoteImported(job));
    expect(await screen.findByText("Archive logs")).toBeTruthy();
    expect(
      screen.getByText("cronJobs.importReviewProjectDirRequired"),
    ).toBeTruthy();
    expect(screen.getByText("cronJobs.list.setDir")).toBeTruthy();
    expect(screen.queryByText("cronJobs.importReviewApprove")).toBeNull();
  });
  it("handleToggleEnabled delegates to the hook", async () => {
    const toggleEnabled = vi.fn();
    const handlers = await renderPage({ jobs: [recurringJob], toggleEnabled });
    await act(async () => {
      await handlers.onToggleEnabled(recurringJob);
    });
    expect(toggleEnabled).toHaveBeenCalledWith(recurringJob);
  });

  it("handleEdit prefills the form for a daily cron job", async () => {
    const handlers = await renderPage({ jobs: [recurringJob] });
    act(() => {
      handlers.onEdit(recurringJob);
    });

    expect(capturedDrawer.props!.open).toBe(true);
    const values =
      mockForm.setFieldsValue.mock.calls[
        mockForm.setFieldsValue.mock.calls.length - 1
      ]?.[0];
    expect(values.scheduleType).toBe("cron");
    expect(values.cronType).toBe("daily");
    expect(values.request.input).toBe("");
    expect(values.cronTime.hour()).toBe(9);
    expect(values.cronTime.minute()).toBe(0);
  });

  it("handleEdit prefills weekly day-of-week and custom cron jobs", async () => {
    const weeklyJob = {
      ...recurringJob,
      id: "job-w",
      schedule: { type: "cron", cron: "30 8 * * mon,wed" },
    };
    const customJob = {
      ...recurringJob,
      id: "job-c",
      schedule: { type: "cron", cron: "*/15 * * * *" },
    };
    const handlers = await renderPage({ jobs: [weeklyJob, customJob] });

    act(() => {
      handlers.onEdit(weeklyJob);
    });
    let values =
      mockForm.setFieldsValue.mock.calls[
        mockForm.setFieldsValue.mock.calls.length - 1
      ]?.[0];
    expect(values.cronType).toBe("weekly");
    expect(values.cronDaysOfWeek).toEqual(["mon", "wed"]);
    expect(values.cronTime.hour()).toBe(8);
    expect(values.cronTime.minute()).toBe(30);

    act(() => {
      handlers.onEdit(customJob);
    });
    values =
      mockForm.setFieldsValue.mock.calls[
        mockForm.setFieldsValue.mock.calls.length - 1
      ]?.[0];
    expect(values.cronType).toBe("minutes");
    expect(values.cronInterval).toBe(15);
  });

  it("handleEdit prefills one-time jobs including repeat settings", async () => {
    const handlers = await renderPage({ jobs: [repeatingJob] });
    act(() => {
      handlers.onEdit(repeatingJob);
    });

    const values =
      mockForm.setFieldsValue.mock.calls[
        mockForm.setFieldsValue.mock.calls.length - 1
      ]?.[0];
    expect(values.scheduleType).toBe("once");
    expect(values.onceRepeatEnabled).toBe(true);
    expect(values.onceRepeatEveryDays).toBe(3);
    expect(values.onceRepeatEndType).toBe("count");
    expect(values.onceRepeatCount).toBe(5);
  });

  it("handleEdit serializes structured request input to pretty JSON", async () => {
    const withInput = {
      ...recurringJob,
      request: { input: { key: "value" } },
    };
    const handlers = await renderPage({ jobs: [withInput] });
    act(() => {
      handlers.onEdit(withInput);
    });
    const values =
      mockForm.setFieldsValue.mock.calls[
        mockForm.setFieldsValue.mock.calls.length - 1
      ]?.[0];
    expect(values.request.input).toBe(
      JSON.stringify({ key: "value" }, null, 2),
    );
    expect(values.request.model_slot_override).toBeNull();
  });
});

// ---------------------------------------------------------------------------
// Drawer submit: schedule building, task-type handling, create vs update
// ---------------------------------------------------------------------------
describe("CronJobsPage drawer submit", () => {
  async function renderPage(overrides: Record<string, unknown> = {}) {
    mockHookReturn(overrides);
    renderWithProviders(<CronJobsPage />);
    await waitFor(() => expect(capturedDrawer.props).toBeTruthy());
    return capturedDrawer.props!;
  }

  it("builds a daily cron schedule and creates the job, closing the drawer on success", async () => {
    const createJob = vi.fn().mockResolvedValue(true);
    const drawer = await renderPage({ createJob });
    // open the drawer first
    const createBtn = screen
      .getAllByRole("button")
      .find((b) => b.textContent?.includes("cronJobs.createJob"));
    fireEvent.click(createBtn!);
    await waitFor(() => expect(screen.getByTestId("job-drawer")).toBeTruthy());

    await act(async () => {
      await drawer.onSubmit({
        name: "New Job",
        task_type: "text",
        scheduleType: "cron",
        cronType: "daily",
        cronTime: dayjs().hour(7).minute(45),
        schedule: { timezone: "UTC" },
        request: { input: "{}" },
      });
    });

    expect(createJob).toHaveBeenCalledTimes(1);
    const submitted = createJob.mock.calls[0][0];
    expect(submitted.schedule).toEqual({
      timezone: "UTC",
      type: "cron",
      cron: "45 7 * * *",
    });
    // text tasks drop the request object and intermediate form keys
    expect(submitted.request).toBeUndefined();
    expect(submitted.scheduleType).toBeUndefined();
    expect(submitted.cronType).toBeUndefined();
    // success closes the drawer
    await waitFor(() => expect(screen.queryByTestId("job-drawer")).toBeNull());
  });

  it("builds a one-time schedule with count-based repeat and updates when editing", async () => {
    const updateJob = vi.fn().mockResolvedValue(true);
    const createJob = vi.fn().mockResolvedValue(true);
    await renderPage({ updateJob, createJob });

    // Enter edit mode so submit takes the update path
    await waitFor(() => expect(capturedColumns.handlers).toBeTruthy());
    act(() => {
      capturedColumns.handlers!.onEdit(recurringJob);
    });

    // Re-read after re-render: onSubmit now closes over editingJob=job
    await act(async () => {
      await capturedDrawer.props!.onSubmit({
        name: "Edited",
        task_type: "text",
        scheduleType: "once",
        onceRunAt: "2026-09-15T08:30:00",
        onceRepeatEnabled: true,
        onceRepeatEveryDays: "4",
        onceRepeatEndType: "count",
        onceRepeatCount: "3",
        schedule: {},
      });
    });

    expect(updateJob).toHaveBeenCalledTimes(1);
    expect(createJob).not.toHaveBeenCalled();
    const [id, submitted] = updateJob.mock.calls[0];
    expect(id).toBe("job-1");
    expect(submitted.schedule.type).toBe("once");
    expect(submitted.schedule.run_at).toBe("2026-09-15T08:30:00");
    expect(submitted.schedule.repeat_every_days).toBe(4);
    expect(submitted.schedule.repeat_end_type).toBe("count");
    expect(submitted.schedule.repeat_count).toBe(3);
    expect(submitted.schedule.repeat_until).toBeUndefined();
    expect(updateJob).toHaveBeenCalledWith("job-1", submitted);
    expect(screen.queryByTestId("job-drawer")).not.toBeInTheDocument();
  });

  it.each(["same task", "another task", "new task", "template"] as const)(
    "keeps the %s editor open after an earlier save succeeds",
    async (nextEditor) => {
      let resolveSave!: (success: boolean) => void;
      const updateJob = vi.fn(
        () => new Promise<boolean>((resolve) => (resolveSave = resolve)),
      );
      await renderPage({ updateJob });
      act(() => capturedColumns.handlers!.onEdit(recurringJob));

      let pendingSave!: Promise<unknown>;
      act(() => {
        pendingSave = capturedDrawer.props!.onSubmit({
          ...recurringJob,
          scheduleType: "cron",
          cronType: "daily",
        }) as Promise<unknown>;
      });
      expect(capturedDrawer.props!.saving).toBe(true);
      act(() => capturedDrawer.props!.onClose());

      const nextJob = {
        ...recurringJob,
        id: nextEditor === "same task" ? recurringJob.id : "job-next",
        name: "Next draft",
      };
      if (nextEditor === "new task") {
        fireEvent.click(
          screen.getByRole("button", { name: "cronJobs.createJob" }),
        );
      } else if (nextEditor === "template") {
        act(() => {
          capturedTemplate.props!.onUseTemplate({ name: "Next draft" });
        });
      } else {
        act(() => capturedColumns.handlers!.onEdit(nextJob));
      }

      const nextEditingJob = capturedDrawer.props!.editingJob;
      expect(capturedDrawer.props!.open).toBe(true);
      await act(async () => {
        resolveSave(true);
        await pendingSave;
      });
      expect(capturedDrawer.props!.open).toBe(true);
      expect(capturedDrawer.props!.editingJob).toBe(nextEditingJob);
      expect(capturedDrawer.props!.saving).toBe(false);
    },
  );

  it.each([false, true])(
    "preserves current saving state when an older save resolves with %s",
    async (success) => {
      let resolvePreviousSave!: (success: boolean) => void;
      let resolveCurrentSave!: (success: boolean) => void;
      const updateJob = vi
        .fn()
        .mockReturnValueOnce(
          new Promise<boolean>((resolve) => (resolvePreviousSave = resolve)),
        )
        .mockReturnValueOnce(
          new Promise<boolean>((resolve) => (resolveCurrentSave = resolve)),
        );
      await renderPage({ updateJob });
      act(() => capturedColumns.handlers!.onEdit(recurringJob));

      let previousSave!: Promise<unknown>;
      act(() => {
        previousSave = capturedDrawer.props!.onSubmit({
          ...recurringJob,
          scheduleType: "cron",
          cronType: "daily",
        }) as Promise<unknown>;
      });
      act(() => capturedDrawer.props!.onClose());
      const nextJob = { ...recurringJob, id: "job-next" };
      act(() => capturedColumns.handlers!.onEdit(nextJob));
      expect(capturedDrawer.props!.saving).toBe(false);

      let currentSave!: Promise<unknown>;
      act(() => {
        currentSave = capturedDrawer.props!.onSubmit({
          ...nextJob,
          scheduleType: "cron",
          cronType: "daily",
        }) as Promise<unknown>;
      });
      expect(capturedDrawer.props!.saving).toBe(true);
      await act(async () => {
        resolvePreviousSave(success);
        await previousSave;
      });
      expect(capturedDrawer.props!.open).toBe(true);
      expect(capturedDrawer.props!.editingJob).toBe(nextJob);
      expect(capturedDrawer.props!.saving).toBe(true);

      await act(async () => {
        resolveCurrentSave(true);
        await currentSave;
      });
      expect(capturedDrawer.props!.open).toBe(false);
      expect(capturedDrawer.props!.editingJob).toBeNull();
      expect(capturedDrawer.props!.saving).toBe(false);
    },
  );

  it.each([null, { provider_id: "provider", model: "model" }])(
    "preserves the request draft when saving fails and retries with model %j",
    async (modelSlot) => {
      const updateJob = vi
        .fn()
        .mockResolvedValueOnce(false)
        .mockResolvedValueOnce(true);
      await renderPage({ updateJob });
      act(() => capturedColumns.handlers!.onEdit(recurringJob));
      const messages = [
        {
          role: "user",
          content: [{ type: "text", text: "Original report" }],
        },
      ];
      const values = {
        name: "Edited agent",
        task_type: "agent",
        scheduleType: "cron",
        cronType: "daily",
        cronTime: dayjs().hour(9).minute(45),
        schedule: { timezone: "Asia/Shanghai" },
        request: {
          input: JSON.stringify(messages, null, 2),
          model_slot_override: modelSlot,
          request_context: {
            model_slot_override: { provider_id: "old", model: "old" },
            project_dir: "/workspace/project",
          },
        },
      };
      const originalRequest = structuredClone(values.request);

      await act(async () => {
        await capturedDrawer.props!.onSubmit(values);
      });
      expect(values.request).toEqual(originalRequest);
      expect(screen.getByTestId("job-drawer")).toBeInTheDocument();
      expect(capturedDrawer.props!.saving).toBe(false);

      await act(async () => {
        await capturedDrawer.props!.onSubmit(values);
      });
      expect(values.request).toEqual(originalRequest);
      expect(updateJob).toHaveBeenCalledTimes(2);
      for (const [, payload] of updateJob.mock.calls) {
        expect(payload.request).not.toBe(values.request);
        expect(payload.request.input).toEqual(messages);
        expect(payload.schedule.cron).toBe("45 9 * * *");
        expect(payload.request.model_slot_override).toEqual(
          modelSlot ?? undefined,
        );
        expect(payload.request.request_context.project_dir).toBe(
          "/workspace/project",
        );
        if (modelSlot === null) {
          expect(
            payload.request.request_context.model_slot_override,
          ).toBeUndefined();
        }
      }
      expect(screen.queryByTestId("job-drawer")).not.toBeInTheDocument();
    },
  );

  it("builds an until-bounded repeat and leaves a missing run_at empty", async () => {
    const createJob = vi.fn().mockResolvedValue(false);
    await renderPage({ createJob });
    // Open the drawer so the "stays open on failure" assertion is meaningful
    const createBtn = screen
      .getAllByRole("button")
      .find((b) => b.textContent?.includes("cronJobs.createJob"));
    fireEvent.click(createBtn!);
    await waitFor(() => expect(screen.getByTestId("job-drawer")).toBeTruthy());

    await act(async () => {
      await capturedDrawer.props!.onSubmit({
        name: "NoRunAt",
        task_type: "text",
        scheduleType: "once",
        onceRepeatEnabled: true,
        onceRepeatEndType: "until",
        onceRepeatUntil: "2026-10-01T00:00:00",
        onceRepeatEveryDays: "2",
        schedule: { timezone: "UTC" },
      });
    });

    const submitted = createJob.mock.calls[0][0];
    expect(submitted.schedule.run_at).toBe("");
    expect(submitted.schedule.repeat_until).toBe("2026-10-01T00:00:00");
    // failed submit keeps the drawer open
    await waitFor(() => expect(capturedDrawer.props!.open).toBe(true));
  });

  it.each([
    { cronType: "minutes", cronInterval: 15, expected: "*/15 * * * *" },
    { cronType: "monthly", cronMonthDay: 31, expected: "30 9 31 * *" },
  ])(
    "serializes visual $cronType schedules without leaking form fields",
    async ({ expected, ...fields }) => {
      const createJob = vi.fn().mockResolvedValue(false);
      const drawer = await renderPage({ createJob });
      await act(async () => {
        await drawer.onSubmit({
          name: "Visual",
          task_type: "text",
          scheduleType: "cron",
          schedule: { timezone: "Asia/Shanghai" },
          cronTime: dayjs().hour(9).minute(30),
          ...fields,
        });
      });
      const submitted = createJob.mock.calls[0][0];
      expect(submitted.schedule.cron).toBe(expected);
      expect(submitted.schedule.timezone).toBe("Asia/Shanghai");
      for (const key of [
        "cronType",
        "cronInterval",
        "cronMonthDay",
        "cronTime",
      ])
        expect(submitted).not.toHaveProperty(key);
    },
  );

  it("builds weekly and custom cron schedules", async () => {
    const createJob = vi.fn().mockResolvedValue(false);
    const drawer = await renderPage({ createJob });

    await act(async () => {
      await drawer.onSubmit({
        name: "Weekly",
        task_type: "text",
        scheduleType: "cron",
        cronType: "weekly",
        cronTime: dayjs().hour(10).minute(15),
        cronDaysOfWeek: ["mon", "fri"],
        schedule: {},
      });
    });
    expect(createJob.mock.calls[0][0].schedule.cron).toBe("15 10 * * mon,fri");

    await act(async () => {
      await drawer.onSubmit({
        name: "Custom",
        task_type: "text",
        scheduleType: "cron",
        cronType: "custom",
        cronCustom: "*/5 * * * *",
        schedule: {},
      });
    });
    expect(createJob.mock.calls[1][0].schedule.cron).toBe("*/5 * * * *");

    // Hourly default when no cronType/time fields are present
    await act(async () => {
      await drawer.onSubmit({
        name: "Plain",
        task_type: "text",
        scheduleType: "cron",
        schedule: {},
      });
    });
    expect(createJob.mock.calls[2][0].schedule.cron).toBe("0 9 * * *");
  });

  it("saves a selected model and removes overrides when returning to Default", async () => {
    const createJob = vi.fn().mockResolvedValue(false);
    const drawer = await renderPage({ createJob });
    const slot = { provider_id: "p", model: "m" };
    for (const selection of [slot, null]) {
      await act(async () => {
        await drawer.onSubmit({
          name: "Agent",
          task_type: "agent",
          schedule: {},
          request: {
            input: "[]",
            model_slot_override: selection,
            request_context: { model_slot_override: slot, custom: true },
          },
        });
      });
    }
    expect(createJob.mock.calls[0][0].request.model_slot_override).toEqual(
      slot,
    );
    expect(
      createJob.mock.calls[1][0].request.model_slot_override,
    ).toBeUndefined();
    expect(createJob.mock.calls[1][0].request.request_context).toEqual({
      custom: true,
    });
  });

  it("parses agent-task request input JSON and keeps it on parse failure", async () => {
    const createJob = vi.fn().mockResolvedValue(false);
    const consoleSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    const drawer = await renderPage({ createJob });

    await act(async () => {
      await drawer.onSubmit({
        name: "Agent",
        task_type: "agent",
        scheduleType: "cron",
        schedule: {},
        request: { input: '{"a":1}' },
      });
    });
    expect(createJob.mock.calls[0][0].request.input).toEqual({ a: 1 });

    await act(async () => {
      await drawer.onSubmit({
        name: "AgentBad",
        task_type: "agent",
        scheduleType: "cron",
        schedule: {},
        request: { input: "{not json" },
      });
    });
    expect(createJob.mock.calls[1][0].request.input).toBe("{not json");
    expect(consoleSpy).toHaveBeenCalled();

    // Agent task without a request object gets one
    await act(async () => {
      await drawer.onSubmit({
        name: "AgentNoReq",
        task_type: "agent",
        scheduleType: "cron",
        schedule: {},
      });
    });
    expect(createJob.mock.calls[2][0].request).toEqual({ input: [] });
    consoleSpy.mockRestore();
  });
});

// ---------------------------------------------------------------------------
// Template flow + create defaults
// ---------------------------------------------------------------------------
describe("CronJobsPage template flow", () => {
  it("create prefills defaults with the user timezone and opens the drawer", async () => {
    mockApi.getUserTimezone.mockResolvedValue({ timezone: "Asia/Shanghai" });
    mockHookReturn();
    renderWithProviders(<CronJobsPage />);

    // Let the timezone fetch settle so the ref holds the fetched value
    await act(async () => {
      await new Promise((res) => setTimeout(res, 0));
    });

    const createBtn = screen
      .getAllByRole("button")
      .find((b) => b.textContent?.includes("cronJobs.createJob"));
    fireEvent.click(createBtn!);

    await waitFor(() => {
      expect(screen.getByTestId("job-drawer")).toBeTruthy();
    });
    const values =
      mockForm.setFieldsValue.mock.calls[
        mockForm.setFieldsValue.mock.calls.length - 1
      ]?.[0];
    expect(values.schedule.timezone).toBe("Asia/Shanghai");
    expect(capturedDrawer.props!.editingJob).toBeNull();
  });

  it("applyTemplate closes the picker, resets the form and opens the drawer", async () => {
    mockHookReturn();
    renderWithProviders(<CronJobsPage />);
    await waitFor(() => expect(capturedTemplate.props).toBeTruthy());

    // Open the picker, then use a template
    const templateBtn = screen
      .getAllByRole("button")
      .find((b) => b.textContent?.includes("cronJobs.createFromTemplate"));
    fireEvent.click(templateBtn!);
    await waitFor(() =>
      expect(screen.getByTestId("template-modal")).toBeTruthy(),
    );

    act(() => {
      capturedTemplate.props!.onUseTemplate({ name: "From Template" });
    });

    expect(mockForm.resetFields).toHaveBeenCalled();
    const values =
      mockForm.setFieldsValue.mock.calls[
        mockForm.setFieldsValue.mock.calls.length - 1
      ]?.[0];
    expect(values.name).toBe("From Template");
    expect(values.schedule.timezone).toBe("UTC");
    await waitFor(() => expect(capturedDrawer.props!.open).toBe(true));
    expect(capturedDrawer.props!.editingJob).toBeNull();
    expect(capturedDrawer.props!.fromTemplate).toBe(true);
    act(() => capturedDrawer.props!.onClose());
    expect(screen.getByTestId("template-modal")).toBeTruthy();
    expect(capturedDrawer.props!.open).toBe(false);
  });

  it("drawer close resets editing state", async () => {
    mockHookReturn({ jobs: [recurringJob] });
    renderWithProviders(<CronJobsPage />);
    await waitFor(() => expect(capturedColumns.handlers).toBeTruthy());

    act(() => {
      capturedColumns.handlers!.onEdit(recurringJob);
    });
    expect(capturedDrawer.props!.editingJob).toBe(recurringJob);

    act(() => {
      capturedDrawer.props!.onClose();
    });
    await waitFor(() => expect(capturedDrawer.props!.open).toBe(false));
    expect(capturedDrawer.props!.editingJob).toBeNull();
  });
});

// ---------------------------------------------------------------------------
// formatSchedule via mobile cards + dispatch target loading edge cases
// ---------------------------------------------------------------------------
describe("CronJobsPage mobile schedule formatting", () => {
  beforeEach(() => {
    setMatchMedia(true);
  });

  it("reads state on demand and retries in the schedule timezone", async () => {
    mockHookReturn({
      jobs: [
        {
          ...oneTimeJob,
          schedule: {
            type: "once",
            run_at: "2026-12-21T23:00:00Z",
            timezone: "Asia/Shanghai",
            repeat_every_days: 2,
          },
        },
      ],
    });
    mockApi.getCronJobState
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce({ next_run_at: "2026-12-23T23:00:00Z" })
      .mockResolvedValueOnce({ next_run_at: null });
    renderWithProviders(<CronJobsPage />);
    const summary = await screen.findByText("2026-12-22 07:00");
    expect(mockApi.getCronJobState).not.toHaveBeenCalled();
    expect(screen.getByText(/Asia\/Shanghai.*2/)).toBeTruthy();
    fireEvent.click(summary);
    fireEvent.click(await screen.findByText("common.retry"));
    expect(await screen.findByText("2026-12-24 07:00:00 +08:00")).toBeTruthy();
    expect(mockApi.getCronJobState).toHaveBeenLastCalledWith(oneTimeJob.id);
    fireEvent.click(screen.getByRole("button", { name: "common.close" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    fireEvent.click(summary);
    expect(await screen.findByText("cronJobs.list.noNext")).toBeTruthy();
  });

  it("formats hourly, daily, weekly, custom and once schedules", async () => {
    const onceAt = dayjs().add(2, "day");
    mockHookReturn({
      jobs: [
        {
          ...recurringJob,
          id: "j-h",
          schedule: { type: "cron", cron: "0 * * * *" },
        },
        {
          ...recurringJob,
          id: "j-d",
          schedule: { type: "cron", cron: "0 9 * * *" },
        },
        {
          ...recurringJob,
          id: "j-w",
          schedule: { type: "cron", cron: "0 9 * * mon,wed" },
        },
        {
          ...recurringJob,
          id: "j-c",
          schedule: { type: "cron", cron: "*/15 * * * *" },
        },
        {
          ...oneTimeJob,
          id: "j-o",
          schedule: {
            type: "once",
            run_at: onceAt.format("YYYY-MM-DDTHH:mm:ss"),
          },
        },
        { ...oneTimeJob, id: "j-n", schedule: { type: "once" } },
      ],
    });
    renderWithProviders(<CronJobsPage />);

    await waitFor(() =>
      expect(screen.getByText("cronJobs.editor.hourly")).toBeTruthy(),
    );
    expect(screen.getByText("cronJobs.cronTypeDaily 09:00")).toBeTruthy();
    expect(
      screen.getByText("cronJobs.cronDayMon / cronJobs.cronDayWed 09:00"),
    ).toBeTruthy();
    expect(screen.getByText('cronJobs.everyMinutes:{"count":15}')).toBeTruthy();
    expect(screen.getByText(onceAt.format("YYYY-MM-DD HH:mm"))).toBeTruthy();
    expect(screen.getByText("-")).toBeTruthy();
  });

  it("offers only verification when a mobile run is uncertain", async () => {
    mockHookReturn({
      jobs: [recurringJob],
      uncertain: new Map([["job-1", Date.now()]]),
    });
    renderWithProviders(<CronJobsPage />);
    expect(await screen.findByText("cronJobs.list.unknown")).toBeTruthy();
    expect(
      screen.getByRole("button", {
        name: "Daily Report · cronJobs.list.verify",
      }),
    ).toBeTruthy();
    expect(
      screen.queryByRole("button", {
        name: /cronJobs.executionHistory|cronJobs.executeNow/,
      }),
    ).toBeNull();
    fireEvent.click(
      screen.getByRole("button", { name: "Daily Report · cronJobs.action" }),
    );
    expect(
      await screen.findByRole("menuitem", { name: "cronJobs.edit" }),
    ).toBeTruthy();
    expect(
      screen.queryByRole("menuitem", { name: "cronJobs.executionHistory" }),
    ).toBeNull();
  });
  it("labels routed results without implying a delivery for silent jobs", async () => {
    const dispatch = { channel: "console", target: { session_id: "inbox-a" } };
    mockHookReturn({
      jobs: [
        { ...recurringJob, dispatch },
        {
          ...recurringJob,
          id: "silent",
          name: "Quiet",
          task_type: "agent",
          dispatch: { ...dispatch, silent: true },
        },
      ],
    });
    renderWithProviders(<CronJobsPage />);
    const routed = (await screen.findByText("Daily Report")).closest("button")!;
    expect(routed).toHaveTextContent("cronJobs.editor.delivery");
    expect(routed).toHaveTextContent("inbox-a");
    const silent = screen.getByText("Quiet").closest("button")!;
    expect(silent).toHaveTextContent("cronJobs.editor.silent");
    expect(silent).not.toHaveTextContent("inbox-a");
  });

  it("mobile action buttons drive toggle, execute-now and history", async () => {
    const toggleEnabled = vi.fn();
    const executeNow = vi.fn().mockResolvedValue(true);
    mockHookReturn({ jobs: [recurringJob], toggleEnabled, executeNow });
    renderWithProviders(<CronJobsPage />);

    await waitFor(() => expect(screen.getByText("Daily Report")).toBeTruthy());
    const edit = screen.getByText("Daily Report").closest("button")!;
    expect(edit).toHaveAttribute("title", "cronJobs.editJob");
    expect(edit).toHaveAttribute("aria-haspopup", "dialog");
    expect(edit).not.toHaveTextContent("cronJobs.editor.delivery");
    const toggle = screen.getByRole("switch", {
      name: "Daily Report cronJobs.enabled",
    });
    expect(toggle).toBeChecked();
    fireEvent.click(toggle);
    expect(toggleEnabled).toHaveBeenCalledWith(recurringJob);

    fireEvent.click(
      screen.getByRole("button", {
        name: "Daily Report · cronJobs.executeNow",
      }),
    );
    expect(executeNow).not.toHaveBeenCalled();
    fireEvent.click(await screen.findByText("cronJobs.executeNowConfirm"));
    expect(executeNow).toHaveBeenCalledWith("job-1");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(screen.queryByText("cronJobs.list.started")).toBeNull();
    expect(
      screen.queryByRole("button", { name: /cronJobs.executionHistory/ }),
    ).toBeNull();
    fireEvent.click(
      screen.getByRole("button", { name: "Daily Report · cronJobs.action" }),
    );
    fireEvent.click(
      await screen.findByRole("menuitem", {
        name: "cronJobs.executionHistory",
      }),
    );
    await waitFor(() =>
      expect(mockApi.getCronJobHistory).toHaveBeenCalledWith("job-1"),
    );
  });
});

describe("CronJobsPage schedule filter", () => {
  it("filters the table by schedule type", async () => {
    mockHookReturn({ jobs: [recurringJob, oneTimeJob] });
    renderWithProviders(<CronJobsPage />);
    await waitFor(() =>
      expect(screen.getByTestId("cron-table").textContent).toBe("rows:2"),
    );

    fireEvent.click(
      screen.getByRole("radio", { name: /cronJobs.editor.date\s*1/ }),
    );
    await waitFor(() =>
      expect(screen.getByTestId("cron-table").textContent).toBe("rows:1"),
    );

    fireEvent.click(screen.getByRole("radio", { name: /common.all\s*2/ }));
    await waitFor(() =>
      expect(screen.getByTestId("cron-table").textContent).toBe("rows:2"),
    );
  });
});

describe("CronJobsPage bootstrap edge cases", () => {
  it("ignores late chat names and preserves the routes on a failed name lookup", async () => {
    let resolve!: (value: unknown[]) => void;
    mockApi.listChats
      .mockReturnValueOnce(
        new Promise((done) => {
          resolve = done;
        }),
      )
      .mockRejectedValueOnce(new Error("names unavailable"));
    const target = { channel: "console", user_id: "me", session_id: "session" };
    mockApi.listCronDispatchTargets.mockResolvedValue({
      items: [target],
      channels: ["console"],
    });
    mockHookReturn();
    renderWithProviders(<CronJobsPage />);
    await waitFor(() => expect(capturedDrawer.props).toBeTruthy());
    expect(mockApi.listChats).not.toHaveBeenCalled();
    await act(async () => {
      await capturedDrawer.props!.onReloadTargets();
      await capturedDrawer.props!.onReloadTargets();
    });
    await act(async () => resolve([{ ...target, name: "old", id: "one" }]));
    expect(capturedDrawer.props!.conversations).toEqual([]);
    expect(capturedDrawer.props!.targetItems).toEqual([target]);
    expect(capturedDrawer.props!.targetsFailed).toBe(true);
  });
  it("ignores a late dispatch failure after a successful editor reload", async () => {
    let rejectFirst!: (error: Error) => void;
    const first = new Promise((_, reject) => {
      rejectFirst = reject;
    });
    mockApi.listCronDispatchTargets
      .mockReturnValueOnce(first)
      .mockResolvedValue({
        channels: ["dingtalk"],
        items: [{ channel: "dingtalk", user_id: "team", session_id: "weekly" }],
      });
    mockHookReturn();
    renderWithProviders(<CronJobsPage />);
    await waitFor(() =>
      expect(mockApi.listCronDispatchTargets).toHaveBeenCalled(),
    );
    await act(async () => {
      await capturedDrawer.props!.onReloadTargets();
    });
    await act(async () => {
      rejectFirst(new Error("late"));
    });
    expect(capturedDrawer.props!.targetChannels).toEqual(["dingtalk"]);
    expect(capturedDrawer.props!.targetItems[0].session_id).toBe("weekly");
    expect(capturedDrawer.props!.targetsFailed).toBe(false);
  });
  it("falls back to console channel when dispatch targets fail to load", async () => {
    mockApi.listCronDispatchTargets.mockRejectedValue(new Error("no targets"));
    const consoleSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    mockHookReturn();
    renderWithProviders(<CronJobsPage />);

    await waitFor(() => expect(capturedDrawer.props).toBeTruthy());
    await waitFor(() =>
      expect(capturedDrawer.props!.targetChannels).toEqual(["console"]),
    );
    expect(capturedDrawer.props!.targetItems).toEqual([]);
    expect(consoleSpy).toHaveBeenCalled();
    consoleSpy.mockRestore();
  });

  it("keeps the calendar usable when the timezone is invalid", async () => {
    mockApi.getUserTimezone.mockResolvedValue({ timezone: "Invalid/Zone" });
    const spy = vi.spyOn(console, "error").mockImplementation(() => {});
    try {
      mockHookReturn({ jobs: [] });
      const { container } = renderWithProviders(<CronJobsPage />);
      fireEvent.click(screen.getByTitle("cronJobs.calendarView"));
      await waitFor(() =>
        expect(spy).toHaveBeenCalledWith(
          "Failed to fetch user timezone:",
          expect.any(RangeError),
        ),
      );
      expect(container.textContent).toContain("UTC");
      const active = () =>
        container.querySelector('[data-day][aria-pressed="true"]');
      const day = active()?.getAttribute("data-day");
      fireEvent.click(screen.getByLabelText("cronJobs.nextMonth"));
      expect(active()).toBeTruthy();
      expect(active()?.getAttribute("data-day")).not.toBe(day);
    } finally {
      spy.mockRestore();
    }
  });

  it("keeps UTC when the timezone fetch fails", async () => {
    mockApi.getUserTimezone.mockRejectedValue(new Error("no tz"));
    const consoleSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    mockHookReturn();
    renderWithProviders(<CronJobsPage />);

    // Wait for the failed fetch to settle, then create: defaults use the
    // timezone ref, which must still be UTC
    await act(async () => {
      await new Promise((res) => setTimeout(res, 0));
    });
    const createBtn = screen
      .getAllByRole("button")
      .find((b) => b.textContent?.includes("cronJobs.createJob"));
    fireEvent.click(createBtn!);
    await waitFor(() => {
      const values =
        mockForm.setFieldsValue.mock.calls[
          mockForm.setFieldsValue.mock.calls.length - 1
        ]?.[0];
      expect(values?.schedule?.timezone).toBe("UTC");
    });
    expect(consoleSpy).toHaveBeenCalled();
    consoleSpy.mockRestore();
  });

  it("places offset-suffixed once jobs on the calendar", async () => {
    const jobWithOffset = {
      ...oneTimeJob,
      id: "job-tz",
      schedule: {
        type: "once",
        run_at: dayjs().add(1, "day").toISOString(),
        timezone: "UTC",
      },
    };
    mockHookReturn({ jobs: [jobWithOffset] });
    renderWithProviders(<CronJobsPage />);
    fireEvent.click(screen.getByTitle("cronJobs.calendarView"));
    await waitFor(() => {
      expect(screen.getByText(/Once Task/)).toBeTruthy();
    });
  });
});
