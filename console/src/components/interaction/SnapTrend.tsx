import { useEffect, useMemo, useRef, useState } from "react";
import { Line, type LineConfig } from "@ant-design/plots";
import NumberFlow from "@number-flow/react";
import { useTranslation } from "react-i18next";
import styles from "./SnapTrend.module.less";

type Point = { date: string; value: number; [key: string]: unknown };
type Chart = Parameters<NonNullable<LineConfig["onReady"]>>[0];

type LegendFilter = { channel: string; values: string[] };

export function SnapTrend({
  config,
  label,
  readoutLabel,
  compact = false,
  direct = false,
}: {
  config: LineConfig;
  label: string;
  readoutLabel?: string;
  compact?: boolean;
  direct?: boolean;
}) {
  const { i18n } = useTranslation();
  const chart = useRef<Chart | null>(null);
  const legend = useRef<LegendFilter>();
  useEffect(() => {
    legend.current = undefined;
  }, [config.data, config.colorField]);
  const plot = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const host = plot.current;
    if (!host || typeof ResizeObserver === "undefined") return;
    // Changing the series layout can resize a retained chart without a
    // window resize. Let G2 fit the existing plot, preserving its legend.
    const observer = new ResizeObserver(([entry]) => {
      if (entry?.contentRect.width > 0) void chart.current?.chart.forceFit();
    });
    observer.observe(host);
    return () => observer.disconnect();
  }, []);
  const touch = useRef<number | null>(null);
  const [selected, setSelected] = useState<string>();
  const points = useMemo(
    () => (Array.isArray(config.data) ? config.data : []) as Point[],
    [config.data],
  );
  const dates = useMemo(
    () => [...new Set(points.map((p) => p.date))].sort(),
    [points],
  );
  const latestDates = useRef(dates);
  latestDates.current = dates;
  const date =
    selected && dates.includes(selected) ? selected : dates[dates.length - 1];
  const index = Math.max(0, dates.indexOf(date ?? ""));
  const seriesField =
    typeof config.colorField === "string" ? config.colorField : "model";
  const selectedPoints = points.filter((p) => p.date === date);
  const lastSelected = useRef<string>();
  const select = (next: number) => {
    const value = dates[Math.max(0, Math.min(dates.length - 1, next))];
    if (!value || lastSelected.current === value) return;
    lastSelected.current = value;
    setSelected(value);
    chart.current?.emit("tooltip:show", { data: { data: { x: value } } });
  };
  const selectAt = (plot: HTMLDivElement, clientX: number, clientY: number) => {
    const rect = plot.getBoundingClientRect();
    // The legend is inside the canvas. Its hit area varies with wrapping.
    const layout = chart.current?.chart?.getView()?.layout;
    if (layout) {
      const y = clientY - rect.top;
      const top = (layout.marginTop ?? 0) + (layout.paddingTop ?? 0);
      if (y < top || y > top + (layout.innerHeight ?? rect.height)) return;
    }
    select(
      Math.round(
        ((clientX - rect.left - 44) / Math.max(1, rect.width - 64)) *
          (dates.length - 1),
      ),
    );
  };
  const interactive = direct && dates.length > 1;
  const chartElement = useMemo(
    () => (
      <Line
        {...config}
        point={dates.length === 1 ? { size: 4 } : config.point}
        paddingLeft={44}
        paddingRight={20}
        scale={{
          ...config.scale,
          x: { type: "point", domain: dates, padding: 0 },
        }}
        interaction={{
          ...config.interaction,
          tooltip: { crosshairs: true, marker: true },
        }}
        onReady={(instance) => {
          chart.current = instance;
          config.onReady?.(instance);
          // G2 rebuilds its legend interaction on resize. Remember series
          // identities, not positions, without retaining the native event.
          const plotChart = instance.chart;
          plotChart.on("legend:filter", ({ data }: { data: LegendFilter }) => {
            legend.current = {
              channel: data.channel,
              values: [...data.values],
            };
          });
          plotChart.on(
            "legend:focus",
            ({ data }: { data: { channel: string; value: string } }) => {
              legend.current = { channel: data.channel, values: [data.value] };
            },
          );
          plotChart.on("legend:reset", () => {
            legend.current = undefined;
          });
          plotChart.on("afterchangesize", () => {
            if (legend.current && chart.current === instance) {
              plotChart.emit("legend:filter", { data: legend.current });
            }
          });
          instance.on(
            "tooltip:show",
            (event: { data?: { data?: { x?: string }; title?: string } }) => {
              const next = event.data?.data?.x ?? event.data?.title;
              if (next && latestDates.current.includes(next)) {
                lastSelected.current = next;
                setSelected(next);
              }
            },
          );
        }}
      />
    ),
    [config, dates],
  );
  return (
    <div className={`${styles.trend} ${compact ? styles.compact : ""}`}>
      <div className={styles.readout} data-trend-readout="">
        <span
          className={styles.sampleDate}
          aria-live={interactive ? "polite" : undefined}
        >
          {readoutLabel && date ? `${readoutLabel} · ` : null}
          <time dateTime={date}>{date ?? "—"}</time>
        </span>
        <div className={styles.values}>
          {selectedPoints.map((point) => (
            <span key={String(point[seriesField])}>
              <small>{String(point[seriesField] ?? label)}</small>
              {Number.isFinite(point.value) ? (
                <NumberFlow
                  value={point.value}
                  locales={compact ? "en" : i18n.language}
                  respectMotionPreference
                  format={{ notation: "compact", maximumFractionDigits: 1 }}
                  transformTiming={{ duration: 180, easing: "ease-out" }}
                />
              ) : (
                "—"
              )}
            </span>
          ))}
        </div>
      </div>
      <div
        ref={plot}
        className={styles.plot}
        data-vaul-no-drag
        {...(interactive && {
          role: "group",
          tabIndex: 0,
          "aria-label": label,
          "aria-keyshortcuts": "ArrowLeft ArrowRight Home End",
          onKeyDown: (event: React.KeyboardEvent<HTMLDivElement>) => {
            if (event.altKey || event.metaKey || event.ctrlKey) return;
            const next: Record<string, number> = {
              ArrowLeft: index - 1,
              ArrowRight: index + 1,
              Home: 0,
              End: dates.length - 1,
            };
            if (!Object.prototype.hasOwnProperty.call(next, event.key)) return;
            event.preventDefault();
            select(next[event.key]);
          },
        })}
        onPointerDown={(event) => {
          if (event.pointerType !== "mouse" && event.isPrimary) {
            touch.current = event.pointerId;
            if (interactive)
              selectAt(event.currentTarget, event.clientX, event.clientY);
          }
        }}
        onPointerMove={(event) => {
          if (
            event.pointerType !== "mouse" &&
            touch.current !== event.pointerId
          )
            return;
          selectAt(event.currentTarget, event.clientX, event.clientY);
        }}
        onPointerUp={() => {
          touch.current = null;
        }}
        onPointerCancel={() => {
          touch.current = null;
        }}
      >
        {chartElement}
      </div>
      {!direct && dates.length > 1 && (
        <input
          className={styles.scrubber}
          type="range"
          min={0}
          max={dates.length - 1}
          step={1}
          value={index}
          aria-label={label}
          aria-valuetext={date}
          onChange={(event) => select(Number(event.target.value))}
        />
      )}
    </div>
  );
}
