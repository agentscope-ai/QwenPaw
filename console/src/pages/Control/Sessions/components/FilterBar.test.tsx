// @vitest-environment jsdom
/** Title filters immediately. The two popover controls commit together. */
import { cleanup, fireEvent, render } from "@testing-library/react";
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

type RecordedInput = Record<string, unknown>;

const h = vi.hoisted(() => ({
  stableT: (key: string) => {
    h.tCalls.push(key);
    return key;
  },
  stableI18n: { language: "en" },
  tCalls: [] as string[],
  // Props of every rendered Input, in DOM order (title first, then user id).
  inputProps: [] as RecordedInput[],
  // Props the Select received on its most recent render.
  selectProps: null as RecordedInput | null,
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: h.stableT, i18n: h.stableI18n }),
}));

vi.mock("@agentscope-ai/design", async () => {
  const actual = await vi.importActual<Record<string, unknown>>(
    "@agentscope-ai/design",
  );
  const RealInput = actual.Input as (props: RecordedInput) => React.ReactNode;

  const Input = (props: RecordedInput) => {
    h.inputProps.push(props);
    return <>{RealInput(props)}</>;
  };

  interface OptionProps {
    value: string;
    children?: React.ReactNode;
    onPick?: (value: string) => void;
  }
  const Option = ({ value, children, onPick }: OptionProps) => (
    <button
      type="button"
      data-testid={`channel-option-${value}`}
      data-value={value}
      onClick={() => onPick?.(value)}
    >
      {children}
    </button>
  );

  const Select = Object.assign(
    (props: RecordedInput) => {
      h.selectProps = props;
      const onPick = props.onChange as (value: string) => void;
      const children = props.children as React.ReactNode;
      return (
        <div
          data-testid="channel-select"
          className={String(props.className ?? "")}
          data-placeholder={String(props.placeholder)}
          data-value={String(props.value)}
          data-allow-clear={String(Boolean(props.allowClear))}
        >
          <button
            type="button"
            data-testid="channel-select-clear"
            onClick={() => onPick(undefined as unknown as string)}
          >
            clear
          </button>
          {React.Children.map(children, (child) =>
            React.isValidElement(child)
              ? React.cloneElement(child as React.ReactElement<OptionProps>, {
                  onPick,
                })
              : child,
          )}
        </div>
      );
    },
    { Option },
  );

  return { ...actual, Input, Select };
});

vi.mock("antd", () => ({
  Popover: ({
    open,
    children,
    content,
    onOpenChange,
  }: {
    open: boolean;
    children: React.ReactElement<{ onClick: () => void }>;
    content: React.ReactNode;
    onOpenChange: (next: boolean) => void;
  }) => (
    <>
      {React.cloneElement(children, { onClick: () => onOpenChange(!open) })}
      {open && content}
    </>
  ),
}));

import { FilterBar } from "./FilterBar";
import styles from "../index.module.less";

type Props = React.ComponentProps<typeof FilterBar>;

function propsOf(overrides: Partial<Props> = {}): Props {
  return {
    filterUserId: "",
    filterChannel: "",
    filterTitle: "",
    uniqueChannels: [],
    onApply: vi.fn(),
    onTitleChange: vi.fn(),
    ...overrides,
  } as Props;
}

function renderBar(overrides: Partial<Props> = {}) {
  const props = propsOf(overrides);
  const utils = render(<FilterBar {...props} />);
  expect(utils.container.querySelectorAll("input")).toHaveLength(1);
  h.inputProps.length = 0;
  fireEvent.click(utils.getByRole("button", { name: "skills.refine" }));
  return { props, ...utils };
}

/** The two text inputs, in DOM order: title first, then user id. */
const inputsOf = (container: HTMLElement) =>
  Array.from(container.querySelectorAll("input")) as HTMLInputElement[];

beforeEach(() => {
  h.tCalls.length = 0;
  h.inputProps.length = 0;
  h.selectProps = null;
});

afterEach(() => {
  cleanup();
});

describe("FilterBar controls", () => {
  it("renders the three controls in a fixed order with their own placeholders", () => {
    const { container, getByTestId } = renderBar();
    const [title, userId] = inputsOf(container);
    expect(title.getAttribute("placeholder")).toBe("sessions.filterTitle");
    expect(userId.getAttribute("placeholder")).toBe("sessions.filterUserId");
    expect(getByTestId("channel-select").dataset.placeholder).toBe(
      "sessions.filterChannel",
    );
    expect(title.getAttribute("aria-label")).toBe("sessions.filterTitle");
    expect(userId.getAttribute("aria-label")).toBe("sessions.filterUserId");
    expect(h.selectProps?.["aria-label"]).toBe("sessions.filterChannel");
  });

  it("keeps the stable class names callers rely on", () => {
    const { container, getByTestId } = renderBar();
    const [title, userId] = inputsOf(container);
    expect(title.className).toBe("sessions-filter-input");
    expect(userId.className).toBe("sessions-filter-input");
    expect(getByTestId("channel-select").className).toBe(
      "sessions-filter-select",
    );
    expect(container.querySelector(`.${styles.filterBar}`)).not.toBeNull();
  });

  it("marks both inputs as clearable", () => {
    renderBar();
    expect(h.inputProps).toHaveLength(2);
    expect(h.inputProps[0].allowClear).toBe(true);
    expect(h.inputProps[1].allowClear).toBe(true);
  });
});

describe("FilterBar controlled values", () => {
  it("shows exactly the props it was given", () => {
    const { container } = renderBar({
      filterTitle: "nightly run",
      filterUserId: "user-42",
      filterChannel: "console",
      uniqueChannels: ["console"],
    });
    const [title, userId] = inputsOf(container);
    expect(title.value).toBe("nightly run");
    expect(userId.value).toBe("user-42");
    expect(h.selectProps!.value).toBe("console");
  });

  it("reports the raw title value through onTitleChange only", () => {
    const onTitleChange = vi.fn();
    const onApply = vi.fn();
    const { container } = renderBar({ onTitleChange, onApply });
    fireEvent.change(inputsOf(container)[0], {
      target: { value: "  Padded Title " },
    });
    expect(onTitleChange).toHaveBeenCalledTimes(1);
    expect(onTitleChange.mock.calls[0][0]).toBe("  Padded Title ");
    expect(onApply).not.toHaveBeenCalled();
  });

  it("reports the raw user id value through onApply only", () => {
    const onTitleChange = vi.fn();
    const onApply = vi.fn();
    const { container } = renderBar({ onTitleChange, onApply });
    fireEvent.change(inputsOf(container)[1], { target: { value: "MiXeD" } });
    expect(onApply).not.toHaveBeenCalled();
    fireEvent.submit(container.querySelector("form")!);
    expect(onApply).toHaveBeenCalledTimes(1);
    expect(onApply).toHaveBeenCalledWith({ user: "MiXeD", channel: "" });
    expect(onTitleChange).not.toHaveBeenCalled();
  });

  it("does not report anything before the user types", () => {
    const onTitleChange = vi.fn();
    const onApply = vi.fn();
    renderBar({ onTitleChange, onApply });
    expect(onTitleChange).not.toHaveBeenCalled();
    expect(onApply).not.toHaveBeenCalled();
  });
});

describe("FilterBar layout switch", () => {
  it("gives every control a full width style on mobile", () => {
    renderBar();
    expect(h.inputProps[0].style).toEqual({ width: "100%" });
    expect(h.inputProps[1].style).toEqual({ width: "100%" });
    expect(h.selectProps!.style).toEqual({ width: "100%" });
  });

  it("keeps the title in the toolbar and both advanced fields in the form", () => {
    const { container } = renderBar();
    const [title, user] = inputsOf(container);
    expect(title.closest("form")).toBeNull();
    expect(user.closest("form")).toContainElement(
      container.querySelector(".sessions-filter-select"),
    );
    expect(title.style.width).toBe("100%");
  });

  it("routes Tab and Escape while the popover is opening", () => {
    const { getByRole, container } = renderBar();
    const button = getByRole("button", { name: "skills.refine" });
    button.focus();
    fireEvent.keyDown(button, { key: "Tab" });
    expect(inputsOf(container)[1]).toHaveFocus();
    button.focus();
    fireEvent.keyDown(button, { key: "Escape" });
    expect(inputsOf(container)).toHaveLength(1);
    expect(button).toHaveFocus();
  });

  it("discards a draft on Escape and restores focus to the trigger", () => {
    const { getByRole, container, props } = renderBar({
      filterUserId: "original",
    });
    const input = inputsOf(container)[1];
    fireEvent.change(input, { target: { value: "draft" } });
    fireEvent.keyDown(input, { key: "Escape" });
    const button = getByRole("button", { name: "skills.refine" });
    expect(button).toHaveFocus();
    expect(inputsOf(container)).toHaveLength(1);
    fireEvent.click(button);
    expect(inputsOf(container)[1].value).toBe("original");
    expect(props.onApply).not.toHaveBeenCalled();
  });
});

describe("FilterBar channel select", () => {
  it("hands an empty channel to the widget as undefined", () => {
    renderBar({ filterChannel: "" });
    expect(h.selectProps!.value).toBeUndefined();
  });

  it("hands a real channel through untouched", () => {
    renderBar({ filterChannel: "dingtalk", uniqueChannels: ["dingtalk"] });
    expect(h.selectProps!.value).toBe("dingtalk");
  });

  it("reports the picked option's own value", () => {
    const onApply = vi.fn();
    const { getByTestId, container } = renderBar({
      filterChannel: "",
      uniqueChannels: ["console", "dingtalk"],
      onApply,
    });
    fireEvent.click(getByTestId("channel-option-dingtalk"));
    expect(onApply).not.toHaveBeenCalled();
    fireEvent.submit(container.querySelector("form")!);
    expect(onApply).toHaveBeenCalledTimes(1);
    expect(onApply).toHaveBeenCalledWith({ user: "", channel: "dingtalk" });
  });

  it("normalises a cleared selection to the empty string", () => {
    const onApply = vi.fn();
    const { getByTestId, container } = renderBar({
      filterChannel: "console",
      uniqueChannels: ["console"],
      onApply,
    });
    fireEvent.click(getByTestId("channel-select-clear"));
    expect(onApply).not.toHaveBeenCalled();
    fireEvent.submit(container.querySelector("form")!);
    expect(onApply).toHaveBeenCalledTimes(1);
    expect(onApply).toHaveBeenCalledWith({ user: "", channel: "" });
  });

  it("marks the select as clearable", () => {
    renderBar({ uniqueChannels: [] });
    expect(h.selectProps!.allowClear).toBe(true);
  });
});

describe("FilterBar option list", () => {
  it("renders one option per channel, in the given order", () => {
    const { queryAllByTestId, container } = renderBar({
      uniqueChannels: ["console", "dingtalk", "web"],
    });
    const options = Array.from(
      container.querySelectorAll('[data-testid^="channel-option-"]'),
    );
    expect(options).toHaveLength(3);
    expect(options.map((option) => option.textContent)).toEqual([
      "channels.channelNames.console",
      "channels.channelNames.dingtalk",
      "channels.channelNames.web",
    ]);
    expect(queryAllByTestId("channel-option-console")).toHaveLength(1);
  });

  it("renders no option for an empty channel list", () => {
    const { container } = renderBar({ uniqueChannels: [] });
    expect(
      container.querySelectorAll('[data-testid^="channel-option-"]'),
    ).toHaveLength(0);
  });
});
