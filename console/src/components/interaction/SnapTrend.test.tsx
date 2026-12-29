import { act, fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { SnapTrend } from "./SnapTrend";

const chart = vi.hoisted(() => ({
  chart: { getView: vi.fn(), forceFit: vi.fn(), on: vi.fn(), emit: vi.fn() },
  emit: vi.fn(),
  on: vi.fn(),
}));
vi.mock("@ant-design/plots", () => ({
  Line: ({ onReady }: { onReady: (chart: unknown) => void }) => {
    onReady(chart);
    return <div data-testid="plot" />;
  },
}));
vi.mock("@number-flow/react", () => ({
  default: ({ value }: { value: number }) => <b>{value}</b>,
}));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ i18n: { language: "en" } }),
}));
const data = [
  { date: "2026-09-20", model: "Qwen", value: 120 },
  { date: "2026-09-22", model: "Qwen", value: 360 },
];

describe("SnapTrend", () => {
  it("refits the retained chart on container changes without fitting hidden plots", () => {
    const disconnect = vi.fn();
    const observe = vi.fn();
    let resize!: (entries: { contentRect: { width: number } }[]) => void;
    vi.stubGlobal(
      "ResizeObserver",
      class {
        constructor(callback: typeof resize) {
          resize = callback;
        }
        observe = observe;
        disconnect = disconnect;
      },
    );
    try {
      const { unmount } = render(
        <SnapTrend config={{ data }} label="Usage" direct />,
      );
      expect(observe).toHaveBeenCalledWith(
        screen.getByTestId("plot").parentElement,
      );
      for (const width of [1036, 477, 0, 1036])
        resize([{ contentRect: { width } }]);
      expect(chart.chart.forceFit).toHaveBeenCalledTimes(3);
      unmount();
      expect(disconnect).toHaveBeenCalledOnce();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("reapplies a user's legend filter only on resizes of the same data", () => {
    chart.chart.on.mockClear();
    chart.chart.emit.mockClear();
    const view = render(
      <SnapTrend config={{ data, colorField: "model" }} label="Usage" />,
    );
    const listeners = new Map(
      chart.chart.on.mock.calls.map(([key, fn]) => [key, fn]),
    );
    const resize = () => listeners.get("afterchangesize")();
    resize();
    expect(chart.chart.emit).not.toHaveBeenCalled();
    const values = ["Qwen"];
    listeners.get("legend:filter")({ data: { channel: "color", values } });
    values.push("Atlas");
    resize();
    expect(chart.chart.emit).toHaveBeenCalledWith("legend:filter", {
      data: { channel: "color", values: ["Qwen"] },
    });
    listeners.get("legend:reset")();
    resize();
    expect(chart.chart.emit).toHaveBeenCalledTimes(1);
    listeners.get("legend:focus")({
      data: { channel: "color", value: "Atlas" },
    });
    resize();
    expect(chart.chart.emit).toHaveBeenLastCalledWith("legend:filter", {
      data: { channel: "color", values: ["Atlas"] },
    });
    view.rerender(
      <SnapTrend
        config={{ data: data.slice(1), colorField: "model" }}
        label="Usage"
      />,
    );
    resize();
    expect(chart.chart.emit).toHaveBeenCalledTimes(2);
  });

  it("labels the same daily sample as the readout across date changes", () => {
    render(
      <SnapTrend
        config={{ data, colorField: "model" }}
        label="Usage"
        readoutLabel="Daily usage"
        direct
      />,
    );
    const caption = screen.getByText("Daily usage ·");
    expect(caption).toHaveTextContent("Daily usage · 2026-09-22");
    expect(screen.getByText("360")).toBeInTheDocument();
    fireEvent.keyDown(screen.getByRole("group", { name: "Usage" }), {
      key: "Home",
    });
    expect(caption).toHaveTextContent("Daily usage · 2026-09-20");
    expect(screen.getByText("120")).toBeInTheDocument();
  });

  it("selects dates on the plot without a separate slider in direct mode", () => {
    render(
      <SnapTrend config={{ data, colorField: "model" }} label="Usage" direct />,
    );
    expect(screen.queryByRole("slider")).not.toBeInTheDocument();
    const plot = screen.getByRole("group", { name: "Usage" });
    plot.focus();
    expect(plot).toHaveFocus();
    fireEvent.keyDown(plot, { key: "Home" });
    expect(screen.getByText("120")).toBeInTheDocument();
    fireEvent.keyDown(plot, { key: "ArrowRight" });
    expect(screen.getByText("360")).toBeInTheDocument();
    fireEvent.keyDown(plot, { key: "ArrowLeft" });
    expect(screen.getByText("120")).toBeInTheDocument();
    fireEvent.keyDown(plot, { key: "End" });
    expect(screen.getByText("360")).toBeInTheDocument();
  });

  it("links discrete keyboard-accessible selection to the chart and number", () => {
    render(<SnapTrend config={{ data, colorField: "model" }} label="Date" />);
    expect(screen.getByText("360")).toBeInTheDocument();
    fireEvent.change(screen.getByRole("slider"), { target: { value: "0" } });
    expect(screen.getByText("120")).toBeInTheDocument();
    expect(screen.getByRole("slider")).toHaveAttribute(
      "aria-valuetext",
      "2026-09-20",
    );
    expect(chart.emit).toHaveBeenCalledWith("tooltip:show", {
      data: { data: { x: "2026-09-20" } },
    });
  });

  it("ignores pointer movement on a wrapped legend without losing plot selection", () => {
    chart.chart.getView
      .mockReturnValueOnce({
        layout: { marginTop: 16, paddingTop: 60, innerHeight: 100 },
      })
      .mockReturnValueOnce({
        layout: { marginTop: 16, paddingTop: 60, innerHeight: 100 },
      });
    render(
      <SnapTrend config={{ data, colorField: "model" }} label="Usage" direct />,
    );
    const plot = screen.getByRole("group", { name: "Usage" });
    for (const [clientY, value] of [
      [55, "360"],
      [84, "120"],
    ] as const) {
      const event = new Event("pointermove", { bubbles: true });
      Object.assign(event, { pointerType: "mouse", clientX: 44, clientY });
      fireEvent(plot, event);
      expect(screen.getByText(value)).toBeInTheDocument();
    }
  });

  it("snaps mouse movement to the same point as the numeric readout", () => {
    render(
      <SnapTrend config={{ data, colorField: "model" }} label="Date" compact />,
    );
    const plot = screen.getByTestId("plot").parentElement!;
    const event = new Event("pointermove", { bubbles: true });
    Object.assign(event, { pointerType: "mouse", clientX: 44 });
    fireEvent(plot, event);
    expect(screen.getByText("120")).toBeInTheDocument();
    expect(screen.getByRole("slider")).toHaveAttribute(
      "aria-valuetext",
      "2026-09-20",
    );
  });

  it("returns to a scrubbed date after native chart hover changes selection", () => {
    render(<SnapTrend config={{ data, colorField: "model" }} label="Date" />);
    fireEvent.change(screen.getByRole("slider"), { target: { value: "0" } });
    const listener = chart.on.mock.calls[chart.on.mock.calls.length - 1][1];
    act(() => listener({ data: { title: "2026-09-22" } }));
    expect(screen.getByText("360")).toBeInTheDocument();
    fireEvent.change(screen.getByRole("slider"), { target: { value: "0" } });
    expect(screen.getByText("120")).toBeInTheDocument();
  });

  it("resolves selection against refreshed data without inventing a missing date", () => {
    const { rerender } = render(
      <SnapTrend config={{ data, colorField: "model" }} label="Date" />,
    );
    fireEvent.change(screen.getByRole("slider"), { target: { value: "0" } });
    rerender(
      <SnapTrend
        config={{ data: [data[1]], colorField: "model" }}
        label="Date"
      />,
    );
    expect(screen.getByText("360")).toBeInTheDocument();
    expect(screen.queryByRole("slider")).not.toBeInTheDocument();
    expect(screen.queryByText("2026-09-20")).not.toBeInTheDocument();
  });

  it("does not present missing values as zero", () => {
    render(
      <SnapTrend
        config={{ data: [{ ...data[0], value: null }], colorField: "model" }}
        label="Date"
      />,
    );
    expect(screen.getByText("—")).toBeInTheDocument();
    expect(screen.queryByText("0")).not.toBeInTheDocument();
  });
});
