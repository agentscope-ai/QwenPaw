import { ChatRunLifecycle } from "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/Execution/runLifecycle";
import {
  ConversationVersionSlot,
  useConversationVersionState,
} from "./useConversationVersionState";
import {
  getConversationNavigationVersion,
  initialConversationVersion,
  readConversationVersion,
} from "./versionChoice";
import { ConfigProvider } from "antd";
import * as osModal from "../../os/useOsModal";
import { OsWindowContainerContext } from "../../os/osWindowContainer";
import { LegacyInputObservation } from "./LegacyComposerObservation";
import { createLegacyComposerObservation } from "./legacyComposerState";
import { useContext, useLayoutEffect } from "react";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { beforeEach, afterEach, expect, it, vi } from "vitest";
import i18n from "../../i18n";
import {
  ConversationVersionHost,
  type ConversationVersion,
} from "./ConversationVersionHost";
import { conversationActivity, type ConversationScope } from "./activityGate";
import type { LocalSwitchState } from "./prepareVersionSwitch";
import { useCodingTabsStore } from "../../stores/codingTabsStore";
import { ThemeProvider, useTheme } from "../../contexts/ThemeContext";
import { installThemeTokenSync } from "../../plugins/themeTokens";
import { chatExtensions } from "../../plugins/registry/chatExtensions";
const scope = { agentId: "A", chatId: "chat" };
const idle: LocalSwitchState = { hasUnsentContent: false, contentRevision: 0 };
beforeEach(() => localStorage.removeItem("qwenpaw_conversation_version"));
afterEach(() => vi.restoreAllMocks());
it.each([null, "next", "legacy", "unsupported"])(
  "aligns the startup choice with navigation for saved value %s",
  (saved) => {
    if (saved) localStorage.setItem("qwenpaw_conversation_version", saved);
    const expected =
      saved === "next" || saved === "legacy"
        ? saved
        : initialConversationVersion;
    expect(readConversationVersion()).toBe(expected);
    expect(getConversationNavigationVersion()).toBe(expected);
    expect(localStorage.getItem("qwenpaw_conversation_version")).toBe(saved);
  },
);
it("uses the product startup choice if storage is unavailable", () => {
  vi.mocked(localStorage.getItem).mockImplementationOnce(() => {
    throw new Error("storage unavailable");
  });
  expect(readConversationVersion()).toBe(initialConversationVersion);
});
it.each([null, "next", "legacy"])(
  "uses the acceptance default only when no saved choice exists (%s)",
  (saved) => {
    if (saved) localStorage.setItem("qwenpaw_conversation_version", saved);
    const view = render(
      <ConversationVersionHost scope={scope} defaultVersion="legacy">
        {(version) => <div data-testid="choice">{version}</div>}
      </ConversationVersionHost>,
    );
    try {
      expect(screen.getByTestId("choice")).toHaveTextContent(saved ?? "legacy");
      expect(localStorage.getItem("qwenpaw_conversation_version")).toBe(saved);
    } finally {
      view.unmount();
    }
  },
);
function captureConfirm() {
  const useOriginal = osModal.useOsModal;
  const confirm = vi
    .fn<ReturnType<typeof useOriginal>["confirm"]>()
    .mockReturnValue({
      destroy: vi.fn(),
      update: vi.fn(),
      then: vi.fn(),
    });
  vi.spyOn(osModal, "useOsModal").mockImplementation(function useMockModal() {
    return { ...useOriginal(), confirm };
  });
  return confirm;
}
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}
function Page({
  version,
  owner = scope,
  ready = true,
  read = () => idle,
  events,
  workspaceScopeKey,
}: {
  version: ConversationVersion;
  owner?: ConversationScope;
  ready?: boolean;
  read?: () => LocalSwitchState;
  events?: string[];
  workspaceScopeKey?: string;
}) {
  useConversationVersionState(owner, read, workspaceScopeKey, ready);
  const slot = useContext(ConversationVersionSlot);
  useLayoutEffect(() => {
    events?.push(`mount:${version}:${conversationActivity.isFrozen()}`);
    return () => {
      events?.push(`unmount:${version}:${conversationActivity.isFrozen()}`);
    };
  }, [events, version]);
  return (
    <div data-testid="page">
      {version}:{owner.chatId}
      {version === "next" && <div ref={slot} data-testid="version-slot" />}
    </div>
  );
}
it("invalidates a discard confirmation when another draft instance replaces the page at the same scope", async () => {
  const confirmation = deferred<boolean>();
  const owner = { agentId: "A", chatId: "" };
  const confirmDiscard = vi.fn<(signal: AbortSignal) => Promise<boolean>>(
    () => confirmation.promise,
  );
  const read = () => ({ hasUnsentContent: true, contentRevision: 0 });
  const page = (key: string) => (
    <ConversationVersionHost scope={owner} confirmDiscard={confirmDiscard}>
      {(version) => (
        <Page key={key} owner={owner} version={version} read={read} />
      )}
    </ConversationVersionHost>
  );
  const view = render(page("first-link"));
  try {
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.switchLegacy") }),
    );
    expect(confirmDiscard).toHaveBeenCalledTimes(1);
    const signal = confirmDiscard.mock.calls[0][0];
    view.rerender(page("second-link"));
    expect(signal.aborted).toBe(true);
    expect(conversationActivity.isFrozen()).toBe(false);
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: i18n.t("chat.switchLegacy") }),
      ).toBeEnabled(),
    );
    await act(async () => confirmation.resolve(true));
    expect(screen.getByTestId("page")).toHaveTextContent("next:");
    expect(localStorage.getItem("qwenpaw_conversation_version")).toBeNull();
    expect(conversationActivity.isFrozen()).toBe(false);
  } finally {
    view.unmount();
  }
});
it.each(["next", "legacy"] as const)(
  "releases a pending status read when the %s page is replaced at the same scope",
  async (initial) => {
    const status = deferred<"idle">();
    const retry = deferred<"running">();
    const readStatus = vi
      .fn<
        (
          owner: ConversationScope,
          signal: AbortSignal,
        ) => Promise<"idle" | "running">
      >()
      .mockReturnValueOnce(status.promise)
      .mockReturnValueOnce(retry.promise);
    const host = (visit: string) => (
      <ConversationVersionHost
        scope={scope}
        defaultVersion={initial}
        readStatus={readStatus}
      >
        {(version) => <Page key={visit} version={version} />}
      </ConversationVersionHost>
    );
    const view = render(host("first"));
    const label = i18n.t(
      initial === "next" ? "chat.switchLegacy" : "chat.switchNext",
    );
    try {
      fireEvent.click(screen.getByRole("button", { name: label }));
      expect(conversationActivity.isFrozen()).toBe(true);
      view.rerender(host("replacement"));
      expect(readStatus.mock.calls[0][1].aborted).toBe(true);
      expect(conversationActivity.isFrozen()).toBe(false);
      await waitFor(() =>
        expect(screen.getByRole("button", { name: label })).toBeEnabled(),
      );
      fireEvent.click(screen.getByRole("button", { name: label }));
      expect(readStatus).toHaveBeenCalledTimes(2);
      await act(async () => status.resolve("idle"));
      expect(conversationActivity.isFrozen()).toBe(true);
      expect(readStatus.mock.calls[1][1].aborted).toBe(false);
      await act(async () => retry.resolve("running"));
      expect(conversationActivity.isFrozen()).toBe(false);
      expect(screen.getByTestId("page")).toHaveTextContent(initial + ":chat");
      expect(localStorage.getItem("qwenpaw_conversation_version")).toBeNull();
    } finally {
      view.unmount();
    }
  },
);
it.each(["next", "legacy"] as const)(
  "retains a single keyboard retry after a failed %s status check",
  async (initial) => {
    const status = deferred<"running">();
    const readStatus = vi
      .fn()
      .mockReturnValueOnce(status.promise)
      .mockRejectedValueOnce(new Error("offline"));
    const view = render(
      <ConversationVersionHost
        scope={scope}
        defaultVersion={initial}
        readStatus={readStatus}
      >
        {(version) => <Page version={version} />}
      </ConversationVersionHost>,
    );
    try {
      const trigger = screen.getByRole("button", {
        name: i18n.t(
          initial === "next" ? "chat.switchLegacy" : "chat.switchNext",
        ),
      });
      trigger.focus();
      fireEvent.click(trigger);
      expect(trigger).toBeEnabled();
      expect(trigger).toHaveAttribute("aria-disabled", "true");
      fireEvent.click(trigger);
      expect(readStatus).toHaveBeenCalledOnce();
      await act(async () => status.resolve("running"));
      expect(screen.getByRole("alert")).toHaveTextContent(
        i18n.t("chat.versionSwitch.running"),
      );
      expect(trigger).toHaveFocus();
      expect(trigger).not.toHaveAttribute("aria-disabled");
      await act(async () => fireEvent.click(trigger));
      expect(readStatus).toHaveBeenCalledTimes(2);
      expect(screen.getByRole("alert")).toHaveTextContent(
        i18n.t("chat.versionSwitch.status-unavailable"),
      );
      expect(trigger).toHaveFocus();
      expect(screen.getByTestId("page")).toHaveTextContent(initial);
      expect(conversationActivity.isFrozen()).toBe(false);
    } finally {
      view.unmount();
    }
  },
);

it.each(["active", "replaced", "moved", "confirmed", "confirmed-moved"])(
  "restores focus only on the original page after a switch dialog (%s)",
  async (state) => {
    const modal = captureConfirm();
    const host = (visit: string) => (
      <ConversationVersionHost scope={scope} readStatus={async () => "running"}>
        {(version) => (
          <Page
            key={visit}
            version={version}
            read={() => ({ ...idle, hasUnsentContent: true })}
          />
        )}
      </ConversationVersionHost>
    );
    const view = render(
      <>
        <button>other</button>
        {host("one")}
      </>,
    );
    try {
      const trigger = screen.getByRole("button", {
        name: i18n.t("chat.switchLegacy"),
      });
      fireEvent.click(trigger);
      const dialog = modal.mock.lastCall![0];
      const title = render(<>{dialog.title}</>);
      expect(dialog).toMatchObject({
        transitionName: "",
        maskTransitionName: "",
      });
      await act(async () => {
        if (state.startsWith("confirmed")) await dialog.onOk?.();
        else dialog.onCancel?.();
      });
      if (state === "replaced")
        view.rerender(
          <>
            <button>other</button>
            {host("two")}
          </>,
        );
      if (state.endsWith("moved")) screen.getByText("other").focus();
      title.unmount();
      await new Promise(requestAnimationFrame);
      expect(document.activeElement).toBe(
        state === "active" || state === "confirmed"
          ? trigger
          : state.endsWith("moved")
          ? screen.getByText("other")
          : document.body,
      );
    } finally {
      view.unmount();
    }
  },
);
it.each(["next", "legacy"] as const)(
  "preserves a late draft before committing the switch from %s",
  async (source) => {
    let local = idle;
    let afterStatus = false;
    const readStatus = vi.fn(async () => {
      afterStatus = true;
      return "idle" as const;
    });
    const read = () => {
      if (afterStatus) {
        afterStatus = false;
        queueMicrotask(() => {
          local = { hasUnsentContent: true, contentRevision: 1 };
        });
      }
      return local;
    };
    const view = render(
      <ConversationVersionHost
        scope={scope}
        defaultVersion={source}
        readStatus={readStatus}
      >
        {(version) => <Page version={version} read={read} />}
      </ConversationVersionHost>,
    );
    try {
      await act(async () => {
        fireEvent.click(
          screen.getByRole("button", {
            name: i18n.t(
              source === "next" ? "chat.switchLegacy" : "chat.switchNext",
            ),
          }),
        );
      });
      expect(readStatus).toHaveBeenCalledOnce();
      expect(local.hasUnsentContent).toBe(true);
      expect(screen.getByTestId("page")).toHaveTextContent(source + ":chat");
      expect(screen.getByRole("alert")).toHaveTextContent(
        i18n.t("chat.versionSwitch.content-changed"),
      );
      expect(conversationActivity.isFrozen()).toBe(false);
      expect(localStorage.getItem("qwenpaw_conversation_version")).toBeNull();
    } finally {
      view.unmount();
    }
  },
);
it("defaults to next and commits one mount at a time only after fresh idle, then remembers the choice", async () => {
  const status = deferred<"idle" | "running">();
  const readStatus = vi.fn().mockReturnValue(status.promise);
  const events: string[] = [];
  const view = render(
    <ConversationVersionHost scope={scope} readStatus={readStatus}>
      {(version) => <Page version={version} events={events} />}
    </ConversationVersionHost>,
  );
  expect(screen.getByTestId("page")).toHaveTextContent("next:chat");
  expect(getConversationNavigationVersion()).toBe("next");
  expect(screen.getByTestId("version-slot")).toContainElement(
    screen.getByRole("button", { name: i18n.t("chat.switchLegacy") }),
  );
  fireEvent.click(
    screen.getByRole("button", { name: i18n.t("chat.switchLegacy") }),
  );
  expect(readStatus).toHaveBeenCalledWith(scope, expect.any(AbortSignal));
  expect(screen.getAllByTestId("page")).toHaveLength(1);
  expect(localStorage.getItem("qwenpaw_conversation_version")).toBeNull();
  await act(async () => status.resolve("idle"));
  await waitFor(() =>
    expect(screen.getByTestId("page")).toHaveTextContent("legacy:chat"),
  );
  expect(events).toEqual([
    "mount:next:false",
    "unmount:next:true",
    "mount:legacy:false",
  ]);
  expect(conversationActivity.isFrozen()).toBe(false);
  expect(localStorage.getItem("qwenpaw_conversation_version")).toBe("legacy");
  expect(getConversationNavigationVersion()).toBe("legacy");
  view.unmount();
  render(
    <ConversationVersionHost scope={scope}>
      {(version) => <Page version={version} />}
    </ConversationVersionHost>,
  );
  expect(screen.getByTestId("page")).toHaveTextContent("legacy:chat");
});
it.each(["next", "legacy"] as const)(
  "keeps the mounted %s page and navigation stable during operations despite another tab's preference",
  async (source) => {
    const key = "qwenpaw_conversation_version";
    const target = source === "next" ? "legacy" : "next";
    const readStatus = vi.fn().mockResolvedValue("idle");
    localStorage.setItem(key, source);
    const host = () => (
      <ConversationVersionHost scope={scope} readStatus={readStatus}>
        {(version) => <Page version={version} />}
      </ConversationVersionHost>
    );
    const view = render(host());
    const page = screen.getByTestId("page");
    const trigger = screen.getByRole("button", {
      name: i18n.t(source === "next" ? "chat.switchLegacy" : "chat.switchNext"),
    });
    try {
      for (const operation of [
        "prepare",
        "create",
        "submit",
        "steer",
        "stop",
        "resume",
        "upload",
      ] as const) {
        const lease = conversationActivity.begin(scope, operation);
        expect(lease).not.toBeNull();
        try {
          if (operation === "prepare") {
            localStorage.setItem(key, target);
            fireEvent(
              window,
              new StorageEvent("storage", {
                key,
                oldValue: source,
                newValue: target,
              }),
            );
            view.rerender(host());
          }
          await act(async () => {
            fireEvent.click(trigger);
          });
          expect(screen.getByRole("alert")).toHaveTextContent(
            i18n.t("chat.versionSwitch.busy"),
          );
          expect(screen.getByTestId("page")).toBe(page);
          expect(page).toHaveTextContent(source + ":chat");
          expect(getConversationNavigationVersion()).toBe(source);
          expect(readStatus).not.toHaveBeenCalled();
          expect(localStorage.getItem(key)).toBe(target);
        } finally {
          lease?.release();
        }
      }
      fireEvent.click(trigger);
      await screen.findByText(target + ":chat");
      expect(readStatus).toHaveBeenCalledOnce();
    } finally {
      view.unmount();
    }
  },
);

it("blocks both directions on local state or a missing report without asking the backend", async () => {
  const readStatus = vi.fn().mockResolvedValue("idle");
  const view = render(
    <ConversationVersionHost scope={scope} readStatus={readStatus}>
      {() => <div>unreported page</div>}
    </ConversationVersionHost>,
  );
  fireEvent.click(screen.getByRole("button"));
  await screen.findByRole("alert");
  expect(readStatus).not.toHaveBeenCalled();
  view.unmount();
  localStorage.setItem("qwenpaw_conversation_version", "legacy");
  render(
    <ConversationVersionHost scope={scope} readStatus={readStatus}>
      {(version) => (
        <Page
          version={version}
          read={() => ({ ...idle, blocker: "running" })}
        />
      )}
    </ConversationVersionHost>,
  );
  fireEvent.click(
    screen.getByRole("button", { name: i18n.t("chat.switchNext") }),
  );
  await screen.findByRole("alert");
  expect(screen.getByTestId("page")).toHaveTextContent("legacy");
  expect(readStatus).not.toHaveBeenCalled();
  expect(conversationActivity.isFrozen()).toBe(false);
});
it("keeps the outgoing page if content changes while confirming discard", async () => {
  let local = { ...idle, hasUnsentContent: true };
  const confirmation = deferred<boolean>();
  const readStatus = vi.fn().mockResolvedValue("idle");
  render(
    <ConversationVersionHost
      scope={scope}
      readStatus={readStatus}
      confirmDiscard={() => confirmation.promise}
    >
      {(version) => <Page version={version} read={() => local} />}
    </ConversationVersionHost>,
  );
  fireEvent.click(screen.getByRole("button"));
  local = { ...local, contentRevision: 1 };
  await act(async () => confirmation.resolve(true));
  await screen.findByRole("alert");
  expect(screen.getByTestId("page")).toHaveTextContent("next");
  expect(readStatus).not.toHaveBeenCalled();
  expect(conversationActivity.isFrozen()).toBe(false);
});
it("cancels an old scope check and ignores its late result", async () => {
  const status = deferred<"idle">();
  const readStatus = vi.fn().mockReturnValue(status.promise);
  const view = render(
    <ConversationVersionHost scope={scope} readStatus={readStatus}>
      {(version) => <Page version={version} />}
    </ConversationVersionHost>,
  );
  fireEvent.click(screen.getByRole("button"));
  const signal = readStatus.mock.calls[0][1] as AbortSignal;
  const other = { ...scope, chatId: "other" };
  view.rerender(
    <ConversationVersionHost scope={other} readStatus={readStatus}>
      {(version) => <Page version={version} owner={other} />}
    </ConversationVersionHost>,
  );
  expect(signal.aborted).toBe(true);
  await act(async () => status.resolve("idle"));
  expect(screen.getByTestId("page")).toHaveTextContent("next:other");
  expect(conversationActivity.isFrozen()).toBe(false);
  expect(localStorage.getItem("qwenpaw_conversation_version")).toBeNull();
});
it.each(["legacy", "next"] as const)(
  "waits for the matching %s page to be ready before saving",
  async (target) => {
    const key = "qwenpaw_conversation_version";
    const source = target === "legacy" ? "next" : "legacy";
    localStorage.setItem(key, source);
    const host = (ready: boolean, owner = scope) => (
      <ConversationVersionHost scope={scope} readStatus={async () => "idle"}>
        {(version) => (
          <Page
            version={version}
            owner={owner}
            ready={version === source || ready}
          />
        )}
      </ConversationVersionHost>
    );
    const view = render(host(false));
    fireEvent.click(screen.getByRole("button"));
    await waitFor(() =>
      expect(screen.getByTestId("page")).toHaveTextContent(target),
    );
    expect(localStorage.getItem(key)).toBe(source);
    view.rerender(host(true, { ...scope, chatId: "wrong" }));
    expect(localStorage.getItem(key)).toBe(source);
    view.rerender(host(true));
    await waitFor(() => expect(localStorage.getItem(key)).toBe(target));
    view.unmount();
  },
);

it("keeps the theme and plugin overrides independent of version switches", async () => {
  const root = document.documentElement;
  const wasDark = root.classList.contains("dark-mode");
  const surface = () =>
    getComputedStyle(root).getPropertyValue("--app-surface").trim();
  const initial = surface();
  localStorage.setItem("qwenpaw-theme", "dark");
  localStorage.setItem("qwenpaw_conversation_version", "legacy");
  const stop = installThemeTokenSync();
  const plugin = chatExtensions.setThemeTokens("switch-theme", {
    surface: { light: "#eeffee", dark: "#112211" },
  });
  function ThemeToggle() {
    const { toggleTheme } = useTheme();
    return <button onClick={toggleTheme}>Toggle theme</button>;
  }
  const view = render(
    <ThemeProvider syncRemote={false}>
      <ConversationVersionHost scope={scope} readStatus={async () => "idle"}>
        {(version) => <Page version={version} owner={scope} />}
      </ConversationVersionHost>
      <ThemeToggle />
    </ThemeProvider>,
  );
  try {
    expect(surface()).toBe("#112211");
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.switchNext") }),
    );
    await waitFor(() => expect(readConversationVersion()).toBe("next"));
    expect(localStorage.getItem("qwenpaw-theme")).toBe("dark");
    expect(surface()).toBe("#112211");
    fireEvent.click(screen.getByText("Toggle theme"));
    expect(surface()).toBe("#eeffee");
    act(() => plugin.dispose());
    expect(surface()).toBe(initial);
    expect(localStorage.getItem("qwenpaw-theme")).toBe("light");
    expect(readConversationVersion()).toBe("next");
  } finally {
    view.unmount();
    plugin.dispose();
    stop();
    localStorage.removeItem("qwenpaw-theme");
    root.classList.toggle("dark-mode", wasDark);
  }
});

it("switches in memory when saving the preference fails", async () => {
  const view = render(
    <ConversationVersionHost scope={{ ...scope, chatId: "" }}>
      {(version) => <Page version={version} owner={{ ...scope, chatId: "" }} />}
    </ConversationVersionHost>,
  );
  vi.mocked(localStorage.setItem).mockImplementationOnce(() => {
    throw new Error("storage denied");
  });
  fireEvent.click(screen.getByRole("button"));
  await waitFor(() =>
    expect(screen.getByTestId("page")).toHaveTextContent("legacy"),
  );
  expect(conversationActivity.isFrozen()).toBe(false);
  expect(localStorage.getItem("qwenpaw_conversation_version")).toBeNull();
  expect(await screen.findByRole("status")).toHaveTextContent(
    i18n.t("chat.versionNotSaved"),
  );
  view.unmount();
});

it("observes legacy input readiness, draft revision and loading through the public sender props", () => {
  const owner = createLegacyComposerObservation("visit");
  expect(owner.read().ready).toBe(false);
  const view = render(
    <LegacyInputObservation owner={owner} value="draft" loading={false} />,
  );
  const first = owner.read();
  expect(first).toMatchObject({
    ready: true,
    loading: false,
    hasUnsentContent: true,
  });
  view.rerender(
    <LegacyInputObservation owner={owner} value="edited" loading={true} />,
  );
  expect(owner.read()).toMatchObject({ loading: true, hasUnsentContent: true });
  expect(owner.read().contentRevision).toBeGreaterThan(first.contentRevision);
  view.rerender(
    <LegacyInputObservation owner={owner} value="" loading={false} />,
  );
  expect(owner.read()).toMatchObject({
    ready: true,
    loading: false,
    hasUnsentContent: false,
  });
  view.unmount();
  expect(owner.read().ready).toBe(false);
});

it.each(["canceling", "reconnecting"] as const)(
  "blocks a legacy %s run before its backend acceptance is known",
  async (phase) => {
    const owner = createLegacyComposerObservation("legacy");
    const run = new ChatRunLifecycle({
      runId: "run",
      source: "direct",
      sessionId: scope.chatId,
      cancel: vi.fn(),
    });
    const detach = owner.observeExecution(
      {
        subscribe: run.handle.subscribe,
        getActiveRun: async () => run.handle,
      },
      scope.chatId,
    );
    try {
      owner.input("", false);
      run.markSubmitting();
      run.markDispatched();
      if (phase === "canceling") run.markCanceling();
      else {
        run.markDisconnected();
        expect(owner.read().executionBlocker).toBe("unresolved-submission");
        run.markReconnecting();
      }
      await Promise.resolve();
      expect(owner.read().executionBlocker).toBe("running");
      if (phase === "canceling") run.cancel();
      else run.fail(new Error("offline"));
      expect(owner.read().executionBlocker).toBe("unresolved-submission");
      expect(run.handle.cancel).not.toHaveBeenCalled();
    } finally {
      detach();
    }
  },
);

it.each(["events", "lookup"] as const)(
  "preserves each legacy run when a different run completes during %s",
  async (origin) => {
    const owner = createLegacyComposerObservation("overlap");
    type Controller = Parameters<typeof owner.observeExecution>[0];
    let publish!: Parameters<Controller["subscribe"]>[0];
    const run = (runId: string) =>
      new ChatRunLifecycle({
        runId,
        source: "direct",
        sessionId: scope.chatId,
        cancel: vi.fn(),
        publish: (event) => publish(event),
      });
    const lookup = deferred<ReturnType<typeof run>["handle"] | undefined>();
    const detach = owner.observeExecution(
      {
        subscribe(listener) {
          publish = listener;
          return () => {};
        },
        getActiveRun: () => lookup.promise,
      },
      scope.chatId,
    );
    try {
      owner.input("", false);
      const first = run("first");
      first.markAccepted(scope.chatId);
      const second = run("second");
      second.markSubmitting();
      if (origin === "events") {
        lookup.resolve(undefined);
        await lookup.promise;
      }
      first.complete();
      expect(owner.read().executionBlocker).toBe("running");
      second.markDispatched();
      second.markDisconnected();
      expect(owner.read().requiresRunResolution).toBe(false);
      const third = run("third");
      third.markAccepted(scope.chatId);
      third.markDisconnected();
      second.cancel();
      expect(owner.read()).toMatchObject({
        executionBlocker: "unresolved-submission",
        requiresRunResolution: true,
      });
      third.complete();
      expect(owner.read().executionBlocker).toBe("unresolved-submission");
      expect(owner.read().requiresRunResolution).toBe(false);
      if (origin === "lookup") {
        lookup.resolve(first.handle);
        await lookup.promise;
        expect(owner.read().executionBlocker).toBe("unresolved-submission");
      }
    } finally {
      detach();
    }
  },
);

it("tracks a previously active legacy run even if another run finishes before lookup returns", async () => {
  const owner = createLegacyComposerObservation("lookup");
  type Controller = Parameters<typeof owner.observeExecution>[0];
  let publish!: Parameters<Controller["subscribe"]>[0];
  const existing = new ChatRunLifecycle({
    runId: "existing",
    source: "direct",
    sessionId: scope.chatId,
    cancel: vi.fn(),
  });
  existing.markAccepted(scope.chatId);
  const detach = owner.observeExecution(
    {
      subscribe(listener) {
        publish = listener;
        return () => {};
      },
      getActiveRun: async () => existing.handle,
    },
    scope.chatId,
  );
  try {
    const another = new ChatRunLifecycle({
      runId: "another",
      source: "direct",
      sessionId: scope.chatId,
      cancel: vi.fn(),
      publish,
    });
    another.fail(new Error("not dispatched"));
    expect(owner.read().executionReady).toBe(false);
    await Promise.resolve();
    expect(owner.read().executionReady).toBe(true);
    expect(owner.read().executionBlocker).toBe("running");
  } finally {
    detach();
  }
});

it("releases provisional SDK runs only when they resolve to another session", async () => {
  const owner = createLegacyComposerObservation("unbound");
  type Controller = Parameters<typeof owner.observeExecution>[0];
  let publish!: Parameters<Controller["subscribe"]>[0];
  const detach = owner.observeExecution(
    {
      subscribe(listener) {
        publish = listener;
        return () => {};
      },
      getActiveRun: async () => undefined,
    },
    scope.chatId,
  );
  try {
    await Promise.resolve();
    const run = new ChatRunLifecycle({
      runId: "provisional",
      source: "direct",
      cancel: vi.fn(),
      publish,
    });
    run.markSubmitting();
    expect(owner.read().executionBlocker).toBe("running");
    run.markAccepted("other");
    expect(owner.read().executionBlocker).toBeUndefined();
    const local = new ChatRunLifecycle({
      runId: "local",
      source: "direct",
      cancel: vi.fn(),
      publish,
    });
    local.markAccepted(scope.chatId);
    run.complete();
    expect(owner.read().executionBlocker).toBe("running");
    local.complete();
    expect(owner.read().executionBlocker).toBeUndefined();
  } finally {
    detach();
  }
});

it("keeps legacy attachment uncertainty and does not let a late execution lookup erase newer events", async () => {
  const owner = createLegacyComposerObservation("legacy");
  const lookup = deferred<undefined>();
  type Controller = Parameters<typeof owner.observeExecution>[0];
  let notify!: Parameters<Controller["subscribe"]>[0];
  const unsubscribe = vi.fn();
  const detach = owner.observeExecution(
    {
      subscribe: (listener) => {
        notify = listener;
        return unsubscribe;
      },
      getActiveRun: vi.fn().mockReturnValue(lookup.promise),
    } as Controller,
    "chat",
  );
  const readiness = vi.fn();
  const unsubscribeReady = owner.subscribeReady(readiness);
  owner.input("", false);
  expect(owner.isReady()).toBe(false);
  expect(owner.read().executionReady).toBe(false);
  owner.attachmentAttempted();
  expect(owner.read()).toMatchObject({
    hasUnsentContent: true,
    possibleAttachments: true,
  });
  const event = {
    runId: "run",
    sessionId: "chat",
    source: "direct" as const,
    state: "failed" as const,
    backendAccepted: false,
    backendAcceptance: "unknown" as const,
    timestamp: 1,
  };
  notify(event);
  expect(owner.isReady()).toBe(false);
  lookup.resolve(undefined);
  await lookup.promise;
  expect(owner.read().executionBlocker).toBe("unresolved-submission");
  notify({
    ...event,
    sessionId: "other",
    state: "completed",
    backendAcceptance: "accepted",
  });
  expect(owner.read().executionBlocker).toBe("unresolved-submission");
  notify({ ...event, state: "completed", backendAcceptance: "accepted" });
  expect(owner.read().executionBlocker).toBeUndefined();
  expect(owner.isReady()).toBe(true);
  expect(readiness).toHaveBeenCalled();
  unsubscribeReady();
  readiness.mockClear();
  detach();
  expect(owner.isReady()).toBe(false);
  expect(readiness).not.toHaveBeenCalled();
  notify(event);
  expect(owner.read().executionReady).toBe(false);
  expect(unsubscribe).toHaveBeenCalledOnce();
});

it("translates an existing switch blocker without retrying or abandoning the visit", async () => {
  const previous = i18n.language;
  await i18n.changeLanguage("en");
  const readStatus = vi.fn();
  const local: LocalSwitchState = {
    ...idle,
    blocker: "unresolved-submission",
    canAbandonTracking: true,
  };
  const view = render(
    <ConversationVersionHost scope={scope} readStatus={readStatus}>
      {(version) => <Page version={version} read={() => local} />}
    </ConversationVersionHost>,
  );
  try {
    const page = screen.getByTestId("page");
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.switchLegacy") }),
    );
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Execution is unconfirmed");
    await act(async () => {
      await i18n.changeLanguage("zh");
    });
    expect(alert).toHaveTextContent(
      i18n.t("chat.versionSwitch.unresolved-submission"),
    );
    expect(
      screen.getByRole("button", { name: i18n.t("chat.versionAbandon") }),
    ).toBeEnabled();
    expect(screen.getByTestId("page")).toBe(page);
    expect(readStatus).not.toHaveBeenCalled();
    expect(conversationActivity.isFrozen()).toBe(false);
  } finally {
    view.unmount();
    await i18n.changeLanguage(previous);
  }
});

it.each(["on-render", "before-click", "during-check"])(
  "retires an obsolete abandonment action when history resolves %s",
  async (stage) => {
    const status = deferred<"idle">();
    const readStatus = vi.fn().mockResolvedValue("idle");
    if (stage === "during-check")
      readStatus.mockReturnValueOnce(status.promise);
    const modal = captureConfirm();
    let local: LocalSwitchState = {
      ...idle,
      blocker: "unresolved-submission",
      canAbandonTracking: true,
    };
    const host = () => (
      <ConversationVersionHost scope={scope} readStatus={readStatus}>
        {(version) => <Page version={version} read={() => local} />}
      </ConversationVersionHost>
    );
    const view = render(host());
    try {
      const page = screen.getByTestId("page");
      const switchButton = screen.getByRole("button", {
        name: i18n.t("chat.switchLegacy"),
      });
      fireEvent.click(switchButton);
      const abandon = await screen.findByRole("button", {
        name: i18n.t("chat.versionAbandon"),
      });
      if (stage === "on-render") {
        local = idle;
        view.rerender(host());
      } else {
        if (stage === "before-click") local = idle;
        await act(async () => {
          fireEvent.click(abandon);
          local = idle;
          status.resolve("idle");
        });
      }
      expect(modal).not.toHaveBeenCalled();
      expect(screen.getByTestId("page")).toBe(page);
      expect(screen.queryByRole("alert")).toBeNull();
      expect(abandon).not.toBeInTheDocument();
      expect(conversationActivity.isFrozen()).toBe(false);
      expect(readStatus).toHaveBeenCalledTimes(
        stage === "during-check" ? 1 : 0,
      );
      expect(localStorage.getItem("qwenpaw_conversation_version")).toBeNull();
      fireEvent.click(switchButton);
      await screen.findByText("legacy:chat");
    } finally {
      view.unmount();
    }
  },
);

it("offers a separate unknown exit and switches only after explicit confirmation and another idle check", async () => {
  const modal = captureConfirm();
  const readStatus = vi.fn().mockResolvedValue("idle");
  const local: LocalSwitchState = Object.freeze({
    blocker: "unresolved-submission",
    canAbandonTracking: true,
    hasUnsentContent: false,
    contentRevision: 0,
  });
  const view = render(
    <ConversationVersionHost scope={scope} readStatus={readStatus}>
      {(version) => <Page version={version} read={() => local} />}
    </ConversationVersionHost>,
  );
  fireEvent.click(
    screen.getByRole("button", { name: i18n.t("chat.switchLegacy") }),
  );
  const abandon = await screen.findByRole("button", {
    name: i18n.t("chat.versionAbandon"),
  });
  abandon.focus();
  fireEvent.click(abandon);
  expect(
    screen.getByRole("button", { name: i18n.t("chat.switchLegacy") }),
  ).toHaveFocus();
  await waitFor(() => expect(modal).toHaveBeenCalledOnce());
  expect(readStatus).toHaveBeenCalledOnce();
  expect(screen.getByTestId("page")).toHaveTextContent("next:chat");
  expect(String(modal.mock.lastCall![0].content)).toContain(
    "does not stop the backend",
  );
  expect(modal.mock.lastCall![0].autoFocusButton).toBe("cancel");
  await act(async () => {
    await modal.mock.lastCall![0].onOk?.();
  });
  await waitFor(() =>
    expect(screen.getByTestId("page")).toHaveTextContent("legacy:chat"),
  );
  expect(readStatus).toHaveBeenCalledTimes(2);
  expect(local.blocker).toBe("unresolved-submission");
  view.unmount();
});

it.each(["same", "other"])(
  "confirms scoped file buffers and detects %s workspace changes",
  async (changed) => {
    const workspace = "session:A:conversation-next:chat";
    const other = "session:B:other";
    useCodingTabsStore.setState({
      tabsByAgent: {
        [workspace]: [{ path: "file.txt", content: "draft", dirty: true }],
        [other]: [{ path: "other.txt", content: "other", dirty: true }],
      },
      diffsByAgent: {},
    });
    const modal = captureConfirm();
    const readStatus = vi.fn().mockResolvedValue("idle");
    const view = render(
      <ConversationVersionHost scope={scope} readStatus={readStatus}>
        {(version) => <Page version={version} workspaceScopeKey={workspace} />}
      </ConversationVersionHost>,
    );
    try {
      fireEvent.click(
        screen.getByRole("button", { name: i18n.t("chat.switchLegacy") }),
      );
      await waitFor(() => expect(modal).toHaveBeenCalledOnce());
      expect(String(modal.mock.lastCall![0].content)).toContain(
        "refreshing may lose them",
      );
      expect(String(modal.mock.lastCall![0].content)).toContain(
        "Switching does not save or delete files",
      );
      expect(readStatus).not.toHaveBeenCalled();
      act(() =>
        useCodingTabsStore
          .getState()
          .setTabContent(
            changed === "same" ? workspace : other,
            changed === "same" ? "file.txt" : "other.txt",
            "newer",
          ),
      );
      await act(async () => {
        await modal.mock.lastCall![0].onOk?.();
      });
      if (changed === "same") {
        expect(screen.getByRole("alert")).toHaveTextContent(
          i18n.t("chat.versionSwitch.content-changed"),
        );
        expect(screen.getByTestId("page")).toHaveTextContent("next:chat");
      } else
        expect(screen.getByTestId("page")).toHaveTextContent("legacy:chat");
      expect(
        useCodingTabsStore.getState().tabsByAgent[workspace][0].dirty,
      ).toBe(true);
    } finally {
      view.unmount();
      useCodingTabsStore.setState({ tabsByAgent: {}, diffsByAgent: {} });
    }
  },
);

function BrokenPage(): never {
  throw new Error("synthetic mount failure");
}

it("preserves the source preference on a failed mount and rechecks running and idle before returning", async () => {
  const key = "qwenpaw_conversation_version";
  localStorage.setItem(key, "legacy");
  const readStatus = vi
    .fn()
    .mockResolvedValueOnce("idle")
    .mockResolvedValueOnce("running")
    .mockResolvedValueOnce("idle");
  const view = render(
    <ConversationVersionHost scope={scope} readStatus={readStatus}>
      {(version) =>
        version === "next" ? <BrokenPage /> : <Page version={version} />
      }
    </ConversationVersionHost>,
  );
  try {
    fireEvent.click(screen.getByRole("button"));
    await screen.findByText(i18n.t("chat.versionMountFailed"));
    expect(localStorage.getItem(key)).toBe("legacy");
    const back = screen.getByRole("button", {
      name: i18n.t("chat.switchLegacy"),
    });
    fireEvent.click(back);
    await waitFor(() => expect(back).toBeEnabled());
    expect(readStatus).toHaveBeenCalledTimes(2);
    expect(screen.queryByTestId("page")).toBeNull();
    fireEvent.click(back);
    expect(await screen.findByTestId("page")).toHaveTextContent("legacy");
    expect(readStatus).toHaveBeenCalledTimes(3);
    expect(conversationActivity.isFrozen()).toBe(false);
  } finally {
    view.unmount();
  }
});

it("retries a failed target without another switch and saves only on success", async () => {
  const key = "qwenpaw_conversation_version";
  const readStatus = vi.fn().mockResolvedValue("idle");
  let broken = true;
  const view = render(
    <ConversationVersionHost scope={scope} readStatus={readStatus}>
      {(version) =>
        version === "legacy" && broken ? (
          <BrokenPage />
        ) : (
          <Page version={version} />
        )
      }
    </ConversationVersionHost>,
  );
  try {
    fireEvent.click(screen.getByRole("button"));
    await screen.findByText(i18n.t("chat.versionMountFailed"));
    expect(localStorage.getItem(key)).toBeNull();
    broken = false;
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("common.retry") }),
    );
    await waitFor(() => expect(localStorage.getItem(key)).toBe("legacy"));
    expect(readStatus).toHaveBeenCalledOnce();
  } finally {
    view.unmount();
  }
});

it.each(["unresolved", "crash"])(
  "does not infer local idle after %s",
  async (kind) => {
    const readStatus = vi.fn().mockResolvedValue("idle");
    const host = (broken: boolean) => (
      <ConversationVersionHost
        scope={scope}
        scopeResolved={kind !== "unresolved"}
        readStatus={readStatus}
      >
        {(version) =>
          broken ? (
            <BrokenPage />
          ) : (
            <Page
              version={version}
              read={() => ({ ...idle, blocker: "running" })}
            />
          )
        }
      </ConversationVersionHost>
    );
    const view = render(host(kind === "unresolved"));
    try {
      view.rerender(host(true));
      await screen.findByText(i18n.t("chat.versionMountFailed"));
      await act(async () =>
        fireEvent.click(
          screen.getByRole("button", { name: i18n.t("chat.switchLegacy") }),
        ),
      );
      expect(readStatus).not.toHaveBeenCalled();
      expect(localStorage.getItem("qwenpaw_conversation_version")).toBeNull();
      expect(screen.getByText(i18n.t("chat.versionMountFailed"))).toBeVisible();
    } finally {
      view.unmount();
    }
  },
);

it("does not persist a late ready signal after navigating away from the switching scope", async () => {
  const other = { ...scope, chatId: "other" };
  const host = (owner: ConversationScope) => (
    <ConversationVersionHost scope={owner} readStatus={async () => "idle"}>
      {(version) => (
        <Page
          owner={owner}
          version={version}
          ready={version === "next" || owner === other}
        />
      )}
    </ConversationVersionHost>
  );
  const view = render(host(scope));
  try {
    fireEvent.click(screen.getByRole("button"));
    await waitFor(() =>
      expect(screen.getByTestId("page")).toHaveTextContent("legacy:chat"),
    );
    view.rerender(host(other));
    expect(screen.getByTestId("page")).toHaveTextContent("legacy:other");
    expect(localStorage.getItem("qwenpaw_conversation_version")).toBeNull();
  } finally {
    view.unmount();
  }
});

it("invalidates a failed-page return when the route loses its confirmed owner", async () => {
  const status = deferred<"idle">();
  const readStatus = vi.fn(() => status.promise);
  const host = (resolved: boolean) => (
    <ConversationVersionHost
      scope={scope}
      scopeResolved={resolved}
      readStatus={readStatus}
    >
      {(version) =>
        version === "next" ? <BrokenPage /> : <Page version={version} />
      }
    </ConversationVersionHost>
  );
  const view = render(host(true));
  try {
    fireEvent.click(
      await screen.findByRole("button", { name: i18n.t("chat.switchLegacy") }),
    );
    expect(readStatus).toHaveBeenCalledOnce();
    view.rerender(host(false));
    expect(conversationActivity.isFrozen()).toBe(false);
    await act(async () => status.resolve("idle"));
    expect(screen.getByText(i18n.t("chat.versionMountFailed"))).toBeVisible();
    expect(localStorage.getItem("qwenpaw_conversation_version")).toBeNull();
    expect(conversationActivity.isFrozen()).toBe(false);
  } finally {
    view.unmount();
  }
});

it.each(["legacy", "next"] as const)(
  "distinguishes unresolved routes from new drafts on the mounted %s page",
  async (initial) => {
    const owner = { agentId: "A", chatId: "" };
    const target = initial === "legacy" ? "next" : "legacy";
    const readStatus = vi.fn().mockResolvedValue("idle");
    const confirmDiscard = vi.fn().mockResolvedValue(true);
    const host = (resolved: boolean) => (
      <ConversationVersionHost
        defaultVersion={initial}
        scope={owner}
        scopeResolved={resolved}
        readStatus={readStatus}
        confirmDiscard={confirmDiscard}
      >
        {(version) => (
          <Page
            owner={owner}
            version={version}
            read={() => ({ ...idle, hasUnsentContent: true })}
          />
        )}
      </ConversationVersionHost>
    );
    const view = render(host(false));
    const switchButton = () =>
      screen.getByRole("button", {
        name: i18n.t(
          initial === "legacy" ? "chat.switchNext" : "chat.switchLegacy",
        ),
      });
    try {
      await act(async () => fireEvent.click(switchButton()));
      expect(confirmDiscard).not.toHaveBeenCalled();
      expect(screen.getByRole("alert")).toHaveTextContent(
        i18n.t("chat.versionSwitch.session-transition"),
      );
      expect(screen.getByTestId("page")).toHaveTextContent(initial);
      expect(conversationActivity.isFrozen()).toBe(false);
      view.rerender(host(true));
      expect(screen.queryByRole("alert")).toBeNull();
      await act(async () => fireEvent.click(switchButton()));
      expect(confirmDiscard).toHaveBeenCalledOnce();
      expect(readStatus).not.toHaveBeenCalled();
      expect(screen.getByTestId("page")).toHaveTextContent(target);
    } finally {
      view.unmount();
    }
  },
);

it("cancels a mounted page check when ownership is lost and regained under the same key", async () => {
  const status = deferred<"idle">();
  const readStatus = vi.fn<
    (owner: ConversationScope, signal: AbortSignal) => Promise<"idle">
  >(() => status.promise);
  const host = (resolved: boolean) => (
    <ConversationVersionHost
      scope={scope}
      scopeResolved={resolved}
      readStatus={readStatus}
    >
      {(version) => <Page version={version} />}
    </ConversationVersionHost>
  );
  const view = render(host(true));
  try {
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.switchLegacy") }),
    );
    expect(conversationActivity.isFrozen()).toBe(true);
    view.rerender(host(false));
    expect(conversationActivity.isFrozen()).toBe(false);
    expect(readStatus.mock.calls[0][1].aborted).toBe(true);
    view.rerender(host(true));
    await act(async () => status.resolve("idle"));
    expect(screen.getByTestId("page")).toHaveTextContent("next");
    expect(localStorage.getItem("qwenpaw_conversation_version")).toBeNull();
  } finally {
    view.unmount();
  }
});

it("forgets the pending preference if the target loses its owner before reporting ready", async () => {
  const host = (resolved: boolean, ready: boolean) => (
    <ConversationVersionHost
      scope={scope}
      scopeResolved={resolved}
      readStatus={async () => "idle"}
    >
      {(version) => (
        <Page version={version} ready={version === "next" || ready} />
      )}
    </ConversationVersionHost>
  );
  const view = render(host(true, false));
  try {
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.switchLegacy") }),
    );
    await waitFor(() =>
      expect(screen.getByTestId("page")).toHaveTextContent("legacy:chat"),
    );
    view.rerender(host(false, true));
    view.rerender(host(true, true));
    expect(localStorage.getItem("qwenpaw_conversation_version")).toBeNull();
  } finally {
    view.unmount();
  }
});

it.each([
  ["next", "cancel"],
  ["legacy", "cancel"],
  ["next", "running"],
  ["legacy", "running"],
] as const)(
  "keeps the %s discard dialog in its desktop window and restores focus after %s",
  async (version, outcome) => {
    const overlay = document.createElement("aside");
    document.body.append(overlay);
    const readStatus = vi.fn().mockResolvedValue("running");
    const view = render(
      <ConfigProvider prefixCls="qwenpaw" theme={{ token: { motion: false } }}>
        <OsWindowContainerContext.Provider value={overlay}>
          <ConversationVersionHost
            scope={scope}
            defaultVersion={version}
            readStatus={readStatus}
          >
            {(current) => (
              <Page
                version={current}
                read={() => ({ ...idle, hasUnsentContent: true })}
              />
            )}
          </ConversationVersionHost>
        </OsWindowContainerContext.Provider>
      </ConfigProvider>,
    );
    try {
      const trigger = screen.getByRole("button", {
        name: i18n.t(
          version === "next" ? "chat.switchLegacy" : "chat.switchNext",
        ),
      });
      fireEvent.click(trigger);
      const dialog = await screen.findByRole("dialog");
      expect(overlay).toContainElement(dialog);
      expect(dialog).toHaveClass("qwenpaw-modal");
      const action = screen.getByRole("button", {
        name: i18n.t(outcome === "cancel" ? "common.cancel" : "common.confirm"),
      });
      action.focus();
      fireEvent.click(action);
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      await waitFor(() => expect(trigger).toHaveFocus());
      expect(conversationActivity.isFrozen()).toBe(false);
      expect(readStatus).toHaveBeenCalledTimes(outcome === "cancel" ? 0 : 1);
      if (outcome === "running")
        expect(screen.getByRole("alert")).toHaveTextContent(
          i18n.t("chat.versionSwitch.running"),
        );
      expect(screen.getByTestId("page")).toHaveTextContent(version);
    } finally {
      view.unmount();
      overlay.remove();
    }
  },
);

it.each(["next", "legacy"] as const)(
  "retires a local running warning in %s without dismissing a backend refusal",
  async (initial) => {
    const readStatus = vi.fn().mockResolvedValue("running");
    const renderHost = (state: LocalSwitchState) => (
      <ConversationVersionHost
        scope={scope}
        defaultVersion={initial}
        readStatus={readStatus}
      >
        {(version) => <Page version={version} read={() => state} />}
      </ConversationVersionHost>
    );
    const running: LocalSwitchState = { ...idle, blocker: "running" };
    const view = render(renderHost(running));
    const button = screen.getByRole("button", {
      name: i18n.t(
        initial === "next" ? "chat.switchLegacy" : "chat.switchNext",
      ),
    });
    fireEvent.click(button);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      i18n.t("chat.versionSwitch.running"),
    );
    view.rerender(renderHost(running));
    expect(screen.getByRole("alert")).toBeVisible();
    view.rerender(renderHost(idle));
    expect(screen.queryByRole("alert")).toBeNull();
    expect(readStatus).not.toHaveBeenCalled();
    expect(screen.getByTestId("page")).toHaveTextContent(initial);
    fireEvent.click(button);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      i18n.t("chat.versionSwitch.running"),
    );
    view.rerender(renderHost(idle));
    expect(screen.getByRole("alert")).toBeVisible();
    expect(readStatus).toHaveBeenCalledTimes(1);
    expect(localStorage.getItem("qwenpaw_conversation_version")).toBeNull();
  },
);
