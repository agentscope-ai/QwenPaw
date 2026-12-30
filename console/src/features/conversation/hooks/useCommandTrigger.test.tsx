import { harnessRegistry } from "../../../plugins/harnesses";
import {
  ConversationComposer,
  type ConversationComposerProps,
} from "../components/composer/ConversationComposer";
import {
  act,
  fireEvent,
  render,
  renderHook,
  screen,
  waitFor,
} from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import "../../../i18n";
import { notifySkillChange } from "../../../utils/skillChangeEvents";
import { useCommandTrigger } from "./useCommandTrigger";
import { skillApi } from "../../../api/modules/skill";
import { request } from "../../../api/request";
import { useAgentStore } from "../../../stores/agentStore";
import { chatExtensions } from "../../../plugins/registry/chatExtensions";
import type { SkillSpec } from "../../../api/types/skill";

vi.mock("../../../api/modules/skill", () => ({
  skillApi: { listSkills: vi.fn() },
}));
vi.mock("../../../api/request", () => ({ request: vi.fn() }));
const search = (trigger: ReturnType<typeof useCommandTrigger>["trigger"]) =>
  trigger.search("", new AbortController().signal);

beforeEach(() => {
  vi.mocked(request).mockReset();
  vi.mocked(skillApi.listSkills).mockReset();
  useAgentStore.setState({
    agents: ["A", "B"].map((id) => ({
      id,
      name: id,
      backend: "qwenpaw",
      description: "",
      workspace_dir: "",
      enabled: true,
    })),
    selectedAgent: "unrelated",
  });
});

describe("scoped command catalogs", () => {
  it("isolates failed localized catalogs and malformed values from other slash commands", async () => {
    vi.mocked(skillApi.listSkills).mockResolvedValue([]);
    vi.mocked(request).mockResolvedValue([]);
    const broken = chatExtensions.addSenderSuggestions("broken", {
      id: "broken",
      items: () => {
        throw new Error("unavailable locale");
      },
    });
    const mixed = chatExtensions.addSenderSuggestions("mixed", {
      id: "mixed",
      items: [{ value: 42 as unknown as string }, { value: "working" }],
    });
    try {
      const { result } = renderHook(() => useCommandTrigger("A"));
      await waitFor(() => expect(result.current.modes).toEqual([]));
      const choices = (await search(result.current.trigger)).map(
        (item) => item.insertText,
      );
      expect(choices).toContain("/compact ");
      expect(choices).toContain("/working ");
      expect(choices).not.toContain("/42 ");
    } finally {
      act(() => {
        broken.dispose();
        mixed.dispose();
      });
    }
  });

  it("falls back to the command text when plugin labels fail or suspend", async () => {
    vi.mocked(skillApi.listSkills).mockResolvedValue([]);
    vi.mocked(request).mockResolvedValue([]);
    function Broken(): never {
      throw new Error("broken label");
    }
    function Pending(): never {
      throw new Promise(() => {});
    }
    const registration = chatExtensions.addSenderSuggestions("labels", {
      id: "labels",
      items: [
        { value: "broken", label: <Broken /> },
        { value: "pending", label: <Pending /> },
      ],
    });
    try {
      const { result } = renderHook(() => useCommandTrigger("A"));
      await waitFor(() => expect(result.current.modes).toEqual([]));
      const items = await search(result.current.trigger);
      const { container } = render(
        <>
          {items.map((item) => (
            <span key={item.id}>{item.label}</span>
          ))}
        </>,
      );
      expect(container).toHaveTextContent("/broken");
      expect(container).toHaveTextContent("/pending");
      expect(container).toHaveTextContent("/compact");
    } finally {
      act(() => registration.dispose());
    }
  });

  it("refreshes only the affected market skill directory and ignores stale and retired listeners", async () => {
    let finish!: (data: SkillSpec[]) => void;
    const list = vi
      .mocked(skillApi.listSkills)
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            finish = resolve;
          }),
      )
      .mockResolvedValueOnce([
        { name: "installed", enabled: true, source: "custom" },
      ])
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce([
        { name: "restored", enabled: true, source: "custom" },
      ]);
    vi.mocked(request).mockResolvedValue([
      {
        id: "review",
        name: "Review",
        description: "",
        source: "plugin",
        slash_command: "review",
      },
    ]);
    const view = renderHook(() => useCommandTrigger("A"));
    const items = async () =>
      (await search(view.result.current.trigger)).map(
        (item) => item.insertText,
      );
    await waitFor(() => expect(view.result.current.modes).toHaveLength(1));
    const modes = view.result.current.modes;
    act(() => notifySkillChange("B"));
    expect(list).toHaveBeenCalledTimes(1);
    await act(async () => notifySkillChange("A"));
    expect(list).toHaveBeenCalledTimes(2);
    expect(list.mock.calls[0][1]?.aborted).toBe(true);
    await act(async () =>
      finish([{ name: "retired", enabled: true, source: "custom" }]),
    );
    expect(await items()).toContain("/installed ");
    expect(await items()).not.toContain("/retired ");
    await act(async () => notifySkillChange("A"));
    expect(view.result.current.failed).toBe(true);
    expect(await items()).not.toContain("/installed ");
    expect(await items()).toContain("/review ");
    await act(async () => view.result.current.retry());
    expect(await items()).toContain("/restored ");
    expect(view.result.current.modes).toBe(modes);
    expect(request).toHaveBeenCalledTimes(1);
    view.unmount();
    act(() => notifySkillChange("A"));
    expect(list).toHaveBeenCalledTimes(4);
  });

  it("keeps builtins available and waits for an in-flight refresh before suggesting skills", async () => {
    const api = await vi.importActual<
      typeof import("../../../api/modules/skill")
    >("../../../api/modules/skill");
    api.invalidateSkillCache();
    vi.mocked(skillApi.listSkills).mockImplementation(api.skillApi.listSkills);
    let finish!: (data: unknown) => void;
    vi.mocked(request).mockImplementation(async (path) => {
      if (path === "/skills/refresh")
        return new Promise((resolve) => {
          finish = resolve;
        });
      if (path === "/skills") return [{ name: "retired", enabled: true }];
      return [];
    });
    const refresh = api.skillApi.refreshSkills("A");
    const { result, unmount } = renderHook(() => useCommandTrigger("A"));
    const choices = async () =>
      (await search(result.current.trigger)).map((item) => item.insertText);
    try {
      await waitFor(() => expect(result.current.modes).toEqual([]));
      expect(await choices()).toContain("/compact ");
      expect(await choices()).not.toContain("/retired ");
      await act(async () => {
        finish([{ name: "fresh", enabled: true }]);
        await refresh;
      });
      expect(await choices()).toContain("/fresh ");
      expect(await choices()).not.toContain("/retired ");
    } finally {
      unmount();
      api.invalidateSkillCache();
    }
  });

  it("uses the refreshed skill list when the initial slash lookup finishes late", async () => {
    const api = await vi.importActual<
      typeof import("../../../api/modules/skill")
    >("../../../api/modules/skill");
    api.invalidateSkillCache();
    vi.mocked(skillApi.listSkills).mockImplementation(api.skillApi.listSkills);
    let finish!: (data: unknown) => void;
    vi.mocked(request).mockImplementation(async (path) => {
      if (path === "/skills")
        return new Promise((resolve) => {
          finish = resolve;
        });
      if (path === "/skills/refresh")
        return [
          { name: "retired", enabled: false },
          { name: "current", enabled: true },
        ];
      return [];
    });
    const { result, unmount } = renderHook(() => useCommandTrigger("A"));
    try {
      await act(async () => {
        await api.skillApi.refreshSkills("A");
        finish([{ name: "retired", enabled: true }]);
      });
      const items = (await search(result.current.trigger)).map(
        (item) => item.insertText,
      );
      expect(items).not.toContain("/retired ");
      expect(items).toContain("/current ");
    } finally {
      unmount();
      api.invalidateSkillCache();
    }
  });

  it("uses the explicit agent and ignores a late catalog from the previous agent", async () => {
    let resolveA!: (value: SkillSpec[]) => void;
    vi.mocked(skillApi.listSkills).mockImplementation((agentId) =>
      agentId === "A"
        ? new Promise((resolve) => {
            resolveA = resolve;
          })
        : Promise.resolve([
            { name: "b-skill", source: "custom", enabled: true },
            {
              name: "empty-channel",
              source: "custom",
              enabled: true,
              channels: [],
            },
            {
              name: "all-channel",
              source: "custom",
              enabled: true,
              channels: ["all"],
            },
            {
              name: "console-channel",
              source: "custom",
              enabled: true,
              channels: ["console"],
            },
            { name: "disabled", source: "custom", enabled: false },
            {
              name: "other-channel",
              source: "custom",
              enabled: true,
              channels: ["dingtalk"],
            },
          ]),
    );
    vi.mocked(request).mockResolvedValue([]);
    const { result, rerender } = renderHook(
      ({ agentId }) => useCommandTrigger(agentId),
      { initialProps: { agentId: "A" } },
    );
    rerender({ agentId: "B" });
    await waitFor(async () =>
      expect(
        (await search(result.current.trigger)).map((item) => item.insertText),
      ).toContain("/b-skill "),
    );
    await act(async () =>
      resolveA([{ name: "a-skill", source: "custom", enabled: true }]),
    );
    expect(
      (await search(result.current.trigger)).map((item) => item.insertText),
    ).toEqual([
      "/new ",
      "/clear ",
      "/compact ",
      "/skills ",
      "/all-channel ",
      "/b-skill ",
      "/console-channel ",
      "/empty-channel ",
    ]);
    expect(request).toHaveBeenLastCalledWith(
      "/loops",
      expect.objectContaining({ headers: { "X-Agent-Id": "B" } }),
    );
    expect(skillApi.listSkills).toHaveBeenCalledWith(
      "A",
      expect.objectContaining({ aborted: true }),
    );
    expect(skillApi.listSkills).toHaveBeenLastCalledWith(
      "B",
      expect.objectContaining({ aborted: false }),
    );
  });

  it("uses live external backend commands and removes them when the backend becomes unavailable", async () => {
    const previous = harnessRegistry.getSnapshot();
    useAgentStore.setState({
      agents: useAgentStore
        .getState()
        .agents.map((agent) => ({ ...agent, backend: "codex" })),
    });
    const descriptor = {
      id: "codex",
      label: "Codex",
      plugin_id: "test-harness",
      status: "available" as const,
      config_fields: [],
      capabilities: {
        commands: [{ name: "status", description: "Backend status" }],
      },
    };
    harnessRegistry.syncCatalog([descriptor]);
    const { result, unmount } = renderHook(() => useCommandTrigger("A"));
    try {
      expect(
        (await search(result.current.trigger)).map((item) => item.insertText),
      ).toEqual(["/new ", "/clear ", "/status "]);
      expect(skillApi.listSkills).not.toHaveBeenCalled();
      expect(request).not.toHaveBeenCalled();
      act(() =>
        harnessRegistry.syncCatalog([
          {
            ...descriptor,
            capabilities: {
              commands: [{ name: "help", description: "Backend help" }],
            },
          },
        ]),
      );
      expect(
        (await search(result.current.trigger)).map((item) => item.insertText),
      ).toEqual(["/new ", "/clear ", "/help "]);
      act(() =>
        harnessRegistry.syncCatalog([{ ...descriptor, status: "disabled" }]),
      );
      expect(
        (await search(result.current.trigger)).map((item) => item.insertText),
      ).toEqual(["/new ", "/clear "]);
    } finally {
      unmount();
      harnessRegistry.syncCatalog(previous);
    }
  });

  it("rejects a malformed mode directory and retries it without losing skills", async () => {
    vi.mocked(skillApi.listSkills).mockResolvedValue([
      { name: "lookup", enabled: true, source: "custom" },
    ]);
    vi.mocked(request)
      .mockResolvedValueOnce([
        { id: "bad", name: "Broken", slash_command: null },
      ])
      .mockResolvedValueOnce([
        {
          id: "review",
          name: "Review",
          slash_command: "review",
          description: "",
          source: "plugin",
        },
      ]);
    const { result } = renderHook(() => useCommandTrigger("A"));
    await waitFor(() => expect(result.current.failed).toBe(true));
    expect(
      (await search(result.current.trigger)).map((item) => item.insertText),
    ).toContain("/lookup ");
    act(() => result.current.retry());
    await waitFor(() => expect(result.current.failed).toBe(false));
    expect(
      (await search(result.current.trigger)).map((item) => item.insertText),
    ).toEqual([
      "/new ",
      "/clear ",
      "/compact ",
      "/skills ",
      "/review ",
      "/lookup ",
    ]);
    expect(skillApi.listSkills).toHaveBeenCalledTimes(1);
  });

  it("keeps successful catalog entries when another source fails", async () => {
    vi.mocked(skillApi.listSkills).mockRejectedValue(new Error("offline"));
    vi.mocked(request).mockResolvedValue([
      {
        id: "goal",
        name: "Goal",
        slash_command: "goal",
        description: "",
        source: "builtin",
      },
    ]);
    const { result } = renderHook(() => useCommandTrigger("A"));
    await waitFor(() => expect(result.current.failed).toBe(true));
    expect(
      (await search(result.current.trigger)).map((item) => item.insertText),
    ).toContain("/goal ");
  });
  it("renders only the localized first line of mode help with restricted inline formatting", async () => {
    vi.mocked(skillApi.listSkills).mockResolvedValue([]);
    vi.mocked(request).mockResolvedValue([
      {
        id: "review",
        name: "Review",
        source: "plugin",
        slash_command: "review",
        description: "fallback",
        description_i18n: {
          en: "**Check** `files` [docs](https://example.com)\nDetails",
        },
      },
    ]);
    const { result } = renderHook(() => useCommandTrigger("A"));
    await waitFor(() => expect(result.current.modes).toHaveLength(1));
    const items = await search(result.current.trigger);
    const { container } = render(
      <>{items.find((item) => item.insertText === "/review ")?.description}</>,
    );
    expect(container.querySelector("strong")).toHaveTextContent("Check");
    expect(container.querySelector("code")).toHaveTextContent("files");
    expect(container).toHaveTextContent("docs");
    expect(container).not.toHaveTextContent("Details");
    expect(container.querySelector("a")).toBeNull();
  });

  it("retries only failed skills, preserving the active modes and ignoring repeated clicks", async () => {
    let resolve!: (value: SkillSpec[]) => void;
    vi.mocked(skillApi.listSkills)
      .mockRejectedValueOnce(new Error("offline"))
      .mockImplementationOnce(
        () =>
          new Promise((done) => {
            resolve = done;
          }),
      );
    vi.mocked(request).mockResolvedValue([
      {
        id: "review",
        name: "Review",
        source: "plugin",
        slash_command: "review",
        description: "",
      },
    ]);
    const { result } = renderHook(() => useCommandTrigger("A"));
    await waitFor(() => expect(result.current.failed).toBe(true));
    const { retry, modes } = result.current;
    act(() => {
      retry();
      retry();
    });
    expect(result.current.retrying).toBe(true);
    expect(result.current.modes).toBe(modes);
    expect(skillApi.listSkills).toHaveBeenCalledTimes(2);
    await act(async () =>
      resolve([{ name: "summarize", enabled: true, source: "custom" }]),
    );
    expect(result.current.failed).toBe(false);
    expect(result.current.modes).toBe(modes);
    expect(request).toHaveBeenCalledTimes(1);
    expect(
      (await search(result.current.trigger)).map((item) => item.insertText),
    ).toContain("/summarize ");
  });

  it("aborts a mode retry on agent change and invalidates its callback", async () => {
    let resolve!: (value: unknown[]) => void;
    vi.mocked(skillApi.listSkills).mockResolvedValue([]);
    vi.mocked(request)
      .mockRejectedValueOnce(new Error("offline"))
      .mockImplementationOnce(
        () =>
          new Promise((done) => {
            resolve = done;
          }),
      )
      .mockResolvedValue([]);
    const { result, rerender } = renderHook(
      (id: string) => useCommandTrigger(id),
      { initialProps: "A" },
    );
    await waitFor(() => expect(result.current.failed).toBe(true));
    const { retry } = result.current;
    act(() => retry());
    const signal = vi.mocked(request).mock.calls[1][1]?.signal;
    rerender("B");
    expect(signal?.aborted).toBe(true);
    await act(async () => resolve([{ id: "stale", slash_command: "stale" }]));
    act(() => retry());
    expect(request).toHaveBeenCalledTimes(3);
    expect(skillApi.listSkills).toHaveBeenCalledTimes(2);
    expect(result.current.modes).toEqual([]);
    expect(result.current.failed).toBe(false);
  });

  it("updates existing plugin suggestions on registration and disposal", async () => {
    vi.mocked(skillApi.listSkills).mockResolvedValue([
      { name: "ready", enabled: true, source: "custom" },
    ]);
    vi.mocked(request).mockResolvedValue([]);
    const { result } = renderHook(() => useCommandTrigger("A"));
    let registration!: ReturnType<typeof chatExtensions.addSenderSuggestions>;
    act(() => {
      registration = chatExtensions.addSenderSuggestions("test-plugin", {
        id: "extra",
        items: [{ value: "plugin-command", label: "Plugin command" }],
      });
    });
    try {
      expect(
        (await search(result.current.trigger)).map((item) => item.insertText),
      ).toContain("/plugin-command ");
    } finally {
      act(() => registration.dispose());
    }
    expect(
      (await search(result.current.trigger)).map((item) => item.insertText),
    ).not.toContain("/plugin-command ");
    // An empty failure list is also the initial state while both sources load.
    await waitFor(async () => {
      expect(result.current.modes).toEqual([]);
      expect(
        (await search(result.current.trigger)).map((item) => item.insertText),
      ).toContain("/ready ");
    });
    expect(result.current.failed).toBe(false);
    const stable = result.current.trigger;
    act(() => {
      chatExtensions.addSenderPrefix("unrelated-trigger", {
        id: "prefix",
        node: "extra",
      });
    });
    act(() => chatExtensions.disposeAll("unrelated-trigger"));
    expect(result.current.trigger).toBe(stable);
  });
});

it("publishes modes while skills are still pending and reserves the mode name", async () => {
  let finish!: (items: SkillSpec[]) => void;
  vi.mocked(skillApi.listSkills).mockImplementation(
    () =>
      new Promise((resolve) => {
        finish = resolve;
      }),
  );
  vi.mocked(request).mockResolvedValue([
    {
      id: "review",
      name: "Review",
      source: "plugin",
      slash_command: "review",
      description: "Review changes",
    },
  ]);
  const { result } = renderHook(() => useCommandTrigger("A"));
  await waitFor(() => expect(result.current.modes).toHaveLength(1));
  expect(result.current.failed).toBe(false);
  expect(
    (await search(result.current.trigger)).map((i) => i.insertText),
  ).toContain("/review ");
  await act(async () =>
    finish([
      { name: "review", enabled: true, source: "custom" },
      { name: "notes", enabled: true, source: "custom" },
    ]),
  );
  const items = (await search(result.current.trigger)).map((i) => i.insertText);
  expect(items.filter((x) => x === "/review ")).toHaveLength(1);
  expect(items).toContain("/notes ");
});
it("allows skill retry while modes are still pending without restarting them", async () => {
  let finish!: (items: unknown[]) => void;
  vi.mocked(request).mockImplementation(
    () =>
      new Promise((resolve) => {
        finish = resolve;
      }),
  );
  vi.mocked(skillApi.listSkills)
    .mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValue([{ name: "notes", enabled: true, source: "custom" }]);
  const { result } = renderHook(() => useCommandTrigger("A"));
  await waitFor(() => expect(result.current.failed).toBe(true));
  await act(async () => {
    result.current.retry();
    result.current.retry();
  });
  expect(result.current.failed).toBe(false);
  expect(skillApi.listSkills).toHaveBeenCalledTimes(2);
  expect(request).toHaveBeenCalledTimes(1);
  expect(
    (await search(result.current.trigger)).map((i) => i.insertText),
  ).toContain("/notes ");
  await act(async () => finish([]));
  expect(result.current.modes).toEqual([]);
});

it("recovers from malformed catalogs and ignores stale retries after success", async () => {
  vi.mocked(request).mockResolvedValueOnce({}).mockResolvedValue([]);
  vi.mocked(skillApi.listSkills).mockResolvedValue([]);
  const { result } = renderHook(() => useCommandTrigger("A"));
  await waitFor(() => expect(result.current.failed).toBe(true));
  const retry = result.current.retry;
  await act(async () => retry());
  expect(result.current.failed).toBe(false);
  expect(result.current.modes).toEqual([]);
  act(() => retry());
  expect(request).toHaveBeenCalledTimes(2);
  expect(skillApi.listSkills).toHaveBeenCalledTimes(1);
});

it("keeps a failed source actionable while the other retry is pending", async () => {
  let finish!: (items: SkillSpec[]) => void;
  vi.mocked(skillApi.listSkills)
    .mockRejectedValueOnce(new Error("offline"))
    .mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
  vi.mocked(request)
    .mockRejectedValueOnce(new Error("offline"))
    .mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValue([]);
  const { result } = renderHook(() => useCommandTrigger("A"));
  await waitFor(() => expect(result.current.failed).toBe(true));
  await act(async () => result.current.retry());
  expect(result.current.failed).toBe(true);
  expect(result.current.retrying).toBe(false);
  await act(async () => result.current.retry());
  expect(result.current.modes).toEqual([]);
  expect(skillApi.listSkills).toHaveBeenCalledTimes(2);
  expect(result.current.retrying).toBe(true);
  await act(async () => finish([]));
  expect(result.current.failed).toBe(false);
});

function renderCommands(submit: ConversationComposerProps["onSubmit"]) {
  function Page() {
    const { trigger } = useCommandTrigger("A");
    return (
      <ConversationComposer
        triggers={[trigger]}
        onSubmit={submit}
        onOpenReference={vi.fn()}
      />
    );
  }
  return render(<Page />);
}

it.each(["Enter", "Tab", "click"])(
  "does not accept an unloaded slash suggestion during %s",
  async (key) => {
    vi.mocked(skillApi.listSkills).mockResolvedValue([]);
    vi.mocked(request).mockResolvedValue([]);
    const registration = chatExtensions.addSenderSuggestions("retired", {
      id: "retired",
      items: [{ value: "audit", label: "Review plugin" }],
    });
    const submit = vi.fn();
    const view = renderCommands(submit);
    try {
      const input = view.container.querySelector("textarea")!;
      fireEvent.change(input, { target: { value: "/au", selectionStart: 3 } });
      const editor = screen.getByRole("textbox");
      const button = await screen.findByRole("button", {
        name: "Review plugin",
      });
      act(() => {
        registration.dispose();
        if (key === "click") fireEvent.click(button);
        else fireEvent.keyDown(editor, { key });
      });
      expect(input).toHaveValue("/au");
      expect(submit).not.toHaveBeenCalled();
    } finally {
      view.unmount();
      registration.dispose();
    }
  },
);

it.each(["one", "two"])(
  "keeps slash selection scoped to registration %s when the first duplicate unloads",
  async (choice) => {
    vi.mocked(skillApi.listSkills).mockResolvedValue([]);
    vi.mocked(request).mockResolvedValue([]);
    const entries = ["one", "two"].map((id) =>
      chatExtensions.addSenderSuggestions(id, {
        id: "duplicate",
        items: [{ value: "compact", label: id }],
      }),
    );
    const submit = vi.fn();
    const view = renderCommands(submit);
    try {
      const input = view.container.querySelector("textarea")!;
      fireEvent.change(input, {
        target: { value: "/comp", selectionStart: 5 },
      });
      const editor = screen.getByRole("textbox");
      await screen.findByRole("option", { name: "two" });
      const options = screen.getAllByRole("option");
      expect(options).toHaveLength(3);
      expect(options[0]).toHaveTextContent("/compact");
      expect(options[1]).toHaveTextContent("one");
      fireEvent.keyDown(editor, {
        key: choice === "one" ? "ArrowDown" : "ArrowUp",
      });
      expect(screen.getByRole("option", { selected: true })).toHaveTextContent(
        choice,
      );
      act(() => entries[0].dispose());
      await screen.findByRole("option", { name: "two" });
      if (choice === "one")
        expect(screen.queryByRole("option", { selected: true })).toBeNull();
      else
        expect(
          screen.getByRole("option", { selected: true }),
        ).toHaveTextContent("two");
      fireEvent.keyDown(editor, { key: "Enter" });
      expect(input).toHaveValue(choice === "one" ? "/comp" : "/compact ");
      expect(submit).not.toHaveBeenCalled();
    } finally {
      view.unmount();
      entries.forEach((entry) => entry.dispose());
    }
  },
);

it("keeps valid slash suggestions beside a failed property in the same catalog", async () => {
  vi.mocked(skillApi.listSkills).mockResolvedValue([]);
  vi.mocked(request).mockResolvedValue([]);
  const entry = chatExtensions.addSenderSuggestions("partial", {
    id: "partial",
    items: [
      { value: "before" },
      {
        value: "bad",
        get label(): string {
          throw new Error("bad label");
        },
      },
      { value: "after" },
    ],
  });
  const { result, unmount } = renderHook(() => useCommandTrigger("A"));
  try {
    await waitFor(() => expect(result.current.modes).toEqual([]));
    const items = await search(result.current.trigger);
    expect(items.slice(-2).map((item) => item.insertText)).toEqual([
      "/before ",
      "/after ",
    ]);
  } finally {
    unmount();
    entry.dispose();
  }
});
