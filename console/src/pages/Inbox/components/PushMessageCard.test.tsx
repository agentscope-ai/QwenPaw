// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render } from "@testing-library/react";
import zh from "../../../locales/zh.json";
import en from "../../../locales/en.json";
import { PushMessageCard } from "./PushMessageCard";
import type { PushMessage } from "../types";

// Verify that the compact row and full cron label use the same task name
// through the interpolation payload handed to `t("inbox.pushCronHeader", opts)`.
// Recording `t` calls therefore doubles as the assertion surface for that
// helper; the key itself is returned verbatim so DOM text stays greppable.
vi.mock("@agentscope-ai/design", async () => ({
  Popover: (await vi.importActual<typeof import("antd")>("antd")).Popover,
}));
const tCalls: Array<{ key: string; opts: unknown }> = [];

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, opts?: unknown) => {
      tCalls.push({ key, opts });
      if (key === "inbox.fromSender")
        return zh.inbox.fromSender.replace(
          "{{name}}",
          (opts as { name: string }).name,
        );
      return key;
    },
  }),
}));

const CRON_HEADER_KEY = "inbox.pushCronHeader";

/** Interpolation payloads passed to `inbox.pushCronHeader`, in call order. */
const cronNames = (): unknown[] =>
  tCalls.filter((c) => c.key === CRON_HEADER_KEY).map((c) => c.opts);

const message = (over: Partial<PushMessage> = {}): PushMessage => ({
  id: "m1",
  channelType: "wechat",
  channelName: "WeCom",
  title: "raw title",
  content: "body text",
  sender: { userId: "u1", username: "alice" },
  createdAt: new Date("2026-09-27T10:00:00+08:00"),
  read: false,
  ...over,
});

interface MountResult {
  container: HTMLElement;
  onView: ReturnType<typeof vi.fn>;
  onDelete: ReturnType<typeof vi.fn>;
  onSelectChange: ReturnType<typeof vi.fn>;
}

const mount = (
  msg: PushMessage,
  extra: { selected?: boolean; selectable?: boolean; selecting?: boolean } = {},
): MountResult => {
  const { selected, selectable = true } = extra;
  tCalls.length = 0;
  const onView = vi.fn();
  const onDelete = vi.fn();
  const onSelectChange = vi.fn();
  const shared = { message: msg, onView, onDelete };
  const { container } = render(
    selectable ? (
      <PushMessageCard
        {...shared}
        onSelectChange={onSelectChange}
        selecting={extra.selecting}
        selected={selected}
      />
    ) : (
      <PushMessageCard {...shared} selected={selected} />
    ),
  );
  return {
    container: container as HTMLElement,
    onView,
    onDelete,
    onSelectChange,
  };
};

const card = (container: HTMLElement) =>
  container.querySelector("[data-inbox-message]") as HTMLElement;
const tag = (container: HTMLElement) => container.querySelector(".ant-tag");
const checkboxInput = (container: HTMLElement) =>
  container.querySelector(".ant-checkbox-input") as HTMLInputElement;
const dangerButton = (container: HTMLElement) =>
  container.querySelector("button[data-icon-button]") as HTMLElement;
beforeEach(() => {
  tCalls.length = 0;
});

afterEach(() => {
  cleanup();
  document.body.innerHTML = "";
});

describe("PushMessageCard cron title rewriting", () => {
  it("routes a cron message title through the cron header key", () => {
    const { container } = mount(
      message({ title: "plain title", metadata: { sourceType: "cron" } }),
    );
    expect(
      card(container).querySelector("[title]")?.getAttribute("title"),
    ).toBe(CRON_HEADER_KEY);
    expect(cronNames()).toEqual([{ name: "plain title" }]);
  });

  it.each([
    ["cron result: nightly", "nightly"],
    ["Cron Result: nightly", "nightly"],
    ["CRON RESULT: nightly", "nightly"],
    ["heartbeat result: heartbeat job", "heartbeat job"],
    ["Heartbeat Result: heartbeat job", "heartbeat job"],
  ])("strips the english prefix %j case-insensitively", (title, expected) => {
    mount(message({ title, metadata: { sourceType: "cron" } }));
    expect(cronNames()).toEqual([{ name: expected }]);
  });

  it.each([
    ["定时任务结果: nightly", "nightly"],
    ["定时任务结果：nightly", "nightly"],
    ["心跳结果：heartbeat job", "heartbeat job"],
    ["心跳结果:heartbeat job", "heartbeat job"],
  ])("strips the chinese prefix %j", (title, expected) => {
    mount(message({ title, metadata: { sourceType: "cron" } }));
    expect(cronNames()).toEqual([{ name: expected }]);
  });

  it.each([
    ["cron result：nightly", "nightly"],
    ["cron result : nightly", "nightly"],
    ["cron result:   spaced   ", "spaced"],
  ])("accepts a fullwidth colon or padding around %j", (title, expected) => {
    mount(message({ title, metadata: { sourceType: "cron" } }));
    expect(cronNames()).toEqual([{ name: expected }]);
  });

  it.each([
    // `results` (plural) and `cronresult` (no space) must survive: both prove
    // the prefix match is anchored to the exact phrase rather than a prefix
    // substring, which a looser pattern would silently swallow.
    ["cron results: nightly", "cron results: nightly"],
    ["cronresult: nightly", "cronresult: nightly"],
    ["plain title", "plain title"],
    ["", ""],
    ["   ", ""],
  ])("leaves %j untouched", (title, expected) => {
    mount(message({ title, metadata: { sourceType: "cron" } }));
    expect(cronNames()).toEqual([{ name: expected }]);
  });

  it("does not strip the prefix when leading whitespace precedes it", () => {
    // Observed contract: the anchor is `^`, so a leading space defeats the
    // prefix match, while the trailing `.trim()` still runs. The visible
    // result is the trimmed original string, prefix included.
    mount(
      message({
        title: "  cron result: nightly",
        metadata: { sourceType: "cron" },
      }),
    );
    expect(cronNames()).toEqual([{ name: "cron result: nightly" }]);
  });

  it("shows the raw title when the message is not from cron", () => {
    const { container } = mount(
      message({
        title: "cron result: nightly",
        metadata: { sourceType: "manual" },
      }),
    );
    expect(card(container).querySelector("[title]")?.textContent).toBe(
      "cron result: nightly",
    );
    expect(cronNames()).toEqual([]);
  });

  it.each([["CRON"], ["Cron"], ["cRoN"]])(
    "treats sourceType %j as cron after lowercasing",
    (sourceType) => {
      const { container } = mount(
        message({ title: "cron result: nightly", metadata: { sourceType } }),
      );
      expect(
        card(container).querySelector("[title]")?.getAttribute("title"),
      ).toBe(CRON_HEADER_KEY);
      expect(cronNames()).toEqual([{ name: "nightly" }]);
    },
  );

  it("does not treat a padded sourceType as cron", () => {
    // Observed contract: sourceType is lowercased but never trimmed, so
    // " cron " misses the equality check and the raw title is shown.
    const { container } = mount(
      message({
        title: "cron result: nightly",
        metadata: { sourceType: " cron " },
      }),
    );
    expect(card(container).querySelector("[title]")?.textContent).toBe(
      "cron result: nightly",
    );
    expect(cronNames()).toEqual([]);
  });

  it.each([
    ["metadata absent", undefined],
    ["metadata empty", {}],
    ["sourceType absent", { sourceId: "s1" }],
    ["sourceType empty string", { sourceType: "" }],
  ])("falls back to the raw title when %s", (_label, metadata) => {
    const { container } = mount(
      message({ title: "cron result: nightly", metadata }),
    );
    expect(card(container).querySelector("[title]")?.textContent).toBe(
      "cron result: nightly",
    );
    expect(cronNames()).toEqual([]);
  });

  it("renders the message body and the channel name", () => {
    const { container } = mount(
      message({ content: "the body", channelName: "Slack HQ" }),
    );
    expect(container.querySelector("[class*=body]")?.textContent).toBe(
      "the body",
    );
    expect(container.textContent).toContain("Slack HQ");
  });

  it("renders the sender username behind the translation key", () => {
    const { container } = mount(
      message({ sender: { userId: "u", username: "bob" } }),
    );
    expect(container.querySelector('[title="来自：bob"]')).toBeTruthy();
    expect(tCalls).toContainEqual({
      key: "inbox.fromSender",
      opts: { name: "bob" },
    });
    expect(en.inbox.fromSender.replace("{{name}}", "bob")).toBe("From: bob");
    expect(zh.inbox.fromSender.replace("{{name}}", "默认智能体")).toBe(
      "来自：默认智能体",
    );
    expect(container.textContent).toContain("bob");
  });

  it("delegates opening without changing read state in the row", () => {
    const msg = message();
    const { container, onView } = mount(msg);
    fireEvent.click(card(container));
    expect(onView).toHaveBeenCalledWith(msg.id);
    expect(msg.read).toBe(false);
    expect(container.querySelector('[aria-label="inbox.unread"]')).toBeTruthy();
  });
});

describe("PushMessageCard read state", () => {
  it("marks an unread message with both the card class and the dot", () => {
    const { container } = mount(message({ read: false }));
    expect(card(container).className).toMatch(/unread/);
    expect(container.querySelectorAll("[class*=unreadDot]").length).toBe(1);
  });

  it("renders a read message with neither the card class nor the dot", () => {
    const { container } = mount(message({ read: true }));
    expect(card(container).className).not.toMatch(/unread/);
    expect(container.querySelectorAll("[class*=unreadDot]").length).toBe(0);
  });
});

describe("PushMessageCard priority tag", () => {
  // The tuple type is spelled out because `it.each` would otherwise widen the
  // first element to `string`, which no longer satisfies the literal union
  // that `PushMessage["metadata"]["priority"]` declares.
  const priorityCases: Array<
    [NonNullable<PushMessage["metadata"]>["priority"], string, boolean, boolean]
  > = [
    ["urgent", "URGENT", true, false],
    ["high", "HIGH", false, true],
    ["low", "LOW", false, true],
  ];

  it.each(priorityCases)(
    "renders a %s priority as %s with error=%s warning=%s",
    (priority, text, isError, isWarning) => {
      const { container } = mount(message({ metadata: { priority } }));
      const el = tag(container);
      expect(el?.textContent).toBe(text);
      expect(el?.classList.contains("ant-tag-error")).toBe(isError);
      expect(el?.classList.contains("ant-tag-warning")).toBe(isWarning);
    },
  );

  it("hides the tag for a normal priority", () => {
    const { container } = mount(message({ metadata: { priority: "normal" } }));
    expect(tag(container)).toBeNull();
  });

  it.each([
    ["metadata absent", undefined],
    ["priority absent", {}],
  ])("hides the tag when %s", (_label, metadata) => {
    const { container } = mount(message({ metadata }));
    expect(tag(container)).toBeNull();
  });
});

describe("PushMessageCard channel presentation", () => {
  it.each([
    "wechat",
    "slack",
    "telegram",
    "discord",
    "email",
    "memory",
    "heartbeat",
    "skill",
    "community",
  ] as const)("uses a neutral icon for %s", (channelType) => {
    const { container } = mount(message({ channelType }));
    const symbol = container.querySelector("[class*=symbol]") as HTMLElement;
    expect(symbol.style.backgroundColor).toBe("");
    expect(symbol.querySelectorAll("svg")).toHaveLength(1);
  });
});

describe("PushMessageCard selection", () => {
  it("omits the checkbox when no selection handler is supplied", () => {
    const { container } = mount(message(), { selectable: false });
    expect(container.querySelectorAll(".ant-checkbox").length).toBe(0);
  });

  it("renders the checkbox when a selection handler is supplied", () => {
    const { container } = mount(message());
    expect(container.querySelectorAll(".ant-checkbox").length).toBe(1);
  });

  it("defaults the checkbox to unchecked", () => {
    // `selected` is omitted entirely so the default-arg path is what runs.
    const { container } = mount(message(), { selected: undefined });
    expect(checkboxInput(container).checked).toBe(false);
  });

  it("reflects an explicitly selected row", () => {
    const { container } = mount(message(), { selected: true });
    expect(checkboxInput(container).checked).toBe(true);
  });

  it("reflects an explicitly unselected row", () => {
    const { container } = mount(message(), { selected: false });
    expect(checkboxInput(container).checked).toBe(false);
  });

  it("reports the row id and the new checked state on toggle", () => {
    const { container, onSelectChange, onView } = mount(
      message({ id: "row-7" }),
    );
    fireEvent.click(checkboxInput(container));
    expect(onSelectChange).toHaveBeenCalledTimes(1);
    expect(onSelectChange).toHaveBeenCalledWith("row-7", true);
    // The click must not bubble into the card's own open handler.
    expect(onView).not.toHaveBeenCalled();
  });
});

describe("PushMessageCard interactions", () => {
  it("opens the message when the card body is clicked", () => {
    const { container, onView, onDelete } = mount(message({ id: "open-me" }));
    fireEvent.click(card(container));
    expect(onView).toHaveBeenCalledTimes(1);
    expect(onView).toHaveBeenCalledWith("open-me");
    expect(onDelete).not.toHaveBeenCalled();
  });

  it("does not open the message when the delete button is clicked", () => {
    const { container, onView } = mount(message());
    fireEvent.click(dangerButton(container));
    expect(onView).not.toHaveBeenCalled();
  });

  it("passes the id and exact opener to the shared review", () => {
    const { container, onDelete, onView } = mount(message());
    const trigger = dangerButton(container);
    fireEvent.click(trigger);
    expect(onDelete).toHaveBeenCalledWith("m1", trigger);
    expect(onView).not.toHaveBeenCalled();
  });
  it("toggles once without opening or offering a conflicting delete", () => {
    const { container, onView, onSelectChange } = mount(message(), {
      selecting: true,
    });
    fireEvent.click(card(container));
    expect(onSelectChange).toHaveBeenCalledExactlyOnceWith("m1", true);
    expect(onView).not.toHaveBeenCalled();
    expect(dangerButton(container)).toBeNull();
  });
  it("shows the normalized name without the redundant channel prefix", () => {
    const { container } = mount(
      message({
        title: "Cron result: daily",
        metadata: { sourceType: "cron" },
      }),
    );
    expect(card(container).querySelector("[title]")?.textContent).toBe("daily");
  });
  it("leaves an unknown time static unless another timestamp is available", () => {
    const { container } = mount(message({ createdAt: null }));
    expect(container.textContent).toContain("inbox.unknownTime");
    expect(container.querySelector("time, [aria-expanded]")).toBeNull();
  });
  it("exposes a real receipt even without an occurrence, without opening the message", () => {
    const { container, onView, onSelectChange } = mount(
      message({
        createdAt: null,
        metadata: { sourceType: "community", payload: { received_at: 100 } },
      }),
    );
    fireEvent.click(container.querySelector("[aria-expanded]")!);
    expect(document.querySelector("time")?.dateTime).toBe(
      new Date(100000).toISOString(),
    );
    expect(onView).not.toHaveBeenCalled();
    expect(onSelectChange).not.toHaveBeenCalled();
  });
});
