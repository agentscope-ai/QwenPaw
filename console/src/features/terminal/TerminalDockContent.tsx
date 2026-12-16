import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Plus, RotateCw, TerminalSquare, X } from "lucide-react";
import { Dropdown } from "antd";
import { useTranslation } from "react-i18next";
import {
  terminalApi,
  type TerminalInfo,
  type TerminalScope,
} from "./terminalApi";
import { TerminalBoundary } from "./TerminalBoundary";
import { lazyWithRetry } from "../../utils/lazyWithRetry";
import styles from "./TerminalDock.module.less";

const TerminalView = lazyWithRetry(() => import("./TerminalView"));

export default function TerminalDockContent({
  scope,
  group,
  isDark,
  open,
  setOpen,
}: {
  scope: TerminalScope;
  group: string;
  isDark: boolean;
  open: boolean;
  setOpen: (open: boolean) => void;
}) {
  const { t } = useTranslation();
  const { agentId, sessionId, chatId, projectDirOverride, allowDraftCreation } =
    scope;
  const [tabs, setTabs] = useState<TerminalInfo[]>([]);
  const [active, setActive] = useState(() => {
    try {
      return sessionStorage.getItem(`qwenpaw-terminal-active:${group}`) || "";
    } catch {
      return "";
    }
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<{
    message: string;
    source: "list" | "action";
  }>();
  const [renaming, setRenaming] = useState("");
  const [title, setTitle] = useState("");
  const mounted = useRef(true);
  const operation = useRef(false);
  const revision = useRef(0);
  const api = useMemo(
    () =>
      terminalApi(
        {
          kind: "session",
          agentId,
          sessionId,
          chatId,
          projectDirOverride,
          allowDraftCreation,
        },
        group,
      ),
    [agentId, sessionId, chatId, projectDirOverride, allowDraftCreation, group],
  );
  // Changes to a draft's persisted Chat ID should not interrupt terminal I/O.
  const io = useMemo(
    () => terminalApi({ kind: "session", agentId, sessionId: "new" }, group),
    [agentId, group],
  );
  const selected = tabs.find((tab) => tab.id === active) ?? tabs[0];
  const markExited = useCallback(
    (terminalId: string, exitCode: number | null) => {
      setTabs((current) =>
        current.map((tab) =>
          tab.id === terminalId
            ? { ...tab, exited: true, exit_code: exitCode }
            : tab,
        ),
      );
    },
    [],
  );
  useEffect(() => {
    if (selected) {
      try {
        sessionStorage.setItem(`qwenpaw-terminal-active:${group}`, selected.id);
      } catch {
        /* Optional preference. */
      }
    }
  }, [group, selected]);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const run = useCallback(async (action: () => Promise<void>) => {
    if (operation.current) return;
    operation.current = true;
    revision.current += 1;
    setBusy(true);
    setError(undefined);
    try {
      await action();
    } catch (cause) {
      if (mounted.current)
        setError({ source: "action", message: String(cause).split(" - ")[0] });
    } finally {
      operation.current = false;
      if (mounted.current) setBusy(false);
    }
  }, []);
  const add = useCallback(() => {
    void run(async () => {
      const tab = await api.create();
      if (!mounted.current) return;
      setTabs((current) => [...current, tab]);
      setActive(tab.id);
    });
  }, [api, run]);
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    let reading = false;
    const refresh = async (createIfEmpty = false) => {
      if (operation.current || reading) return;
      reading = true;
      const currentRevision = revision.current;
      const current = () =>
        !controller.signal.aborted && currentRevision === revision.current;
      try {
        const next = await api.list(controller.signal);
        if (!current()) return;
        setError((previous) =>
          previous?.source === "list" ? undefined : previous,
        );
        setTabs(next);
        if (createIfEmpty && next.length === 0) add();
      } catch (cause) {
        if (current())
          setError({ source: "list", message: String(cause).split(" - ")[0] });
      } finally {
        reading = false;
      }
    };
    refresh(true);
    const timer = window.setInterval(refresh, 60000);
    return () => {
      controller.abort();
      window.clearInterval(timer);
    };
  }, [api, open, add]);

  const closeTabs = (ids: string[]) =>
    void run(async () => {
      let remaining = tabs;
      for (const id of ids) {
        await api.close(id);
        if (!mounted.current) return;
        remaining = remaining.filter((tab) => tab.id !== id);
        setTabs(remaining);
        if (remaining.length === 0) setOpen(false);
      }
    });
  const restart = () =>
    void run(async () => {
      if (!selected) return;
      await api.close(selected.id);
      if (mounted.current)
        setTabs((current) => current.filter((tab) => tab.id !== selected.id));
      const tab = await api.create();
      if (mounted.current) {
        setTabs((current) => [...current, tab]);
        setActive(tab.id);
      }
    });
  const rename = () => {
    const id = renaming;
    setRenaming("");
    if (!title.trim()) return;
    void run(async () => {
      const updated = await api.rename(id, title.trim());
      if (mounted.current)
        setTabs((current) =>
          current.map((tab) => (tab.id === id ? updated : tab)),
        );
    });
  };

  return (
    <section
      style={open ? undefined : { display: "none" }}
      className={styles.dock}
      aria-label={t("terminal.title", "Terminal")}
    >
      <div className={styles.toolbar}>
        <div
          role="tablist"
          className={styles.tabs}
          aria-label={t("terminal.tabs", "Terminal tabs")}
        >
          {tabs.map((tab, index) => (
            <Dropdown
              key={tab.id}
              trigger={["contextMenu"]}
              menu={{
                items: [
                  {
                    key: "current",
                    label: t("terminal.close", "Close terminal"),
                    disabled: busy,
                  },
                  {
                    key: "others",
                    label: t("terminal.closeOthers", "Close other terminals"),
                    disabled: busy || tabs.length < 2,
                  },
                  { type: "divider" },
                  {
                    key: "all",
                    label: t("terminal.closeAll", "Close all terminals"),
                    disabled: busy,
                    danger: true,
                  },
                ],
                onClick: ({ key }) =>
                  closeTabs(
                    tabs
                      .filter(
                        (item) =>
                          key === "all" ||
                          (key === "others"
                            ? item.id !== tab.id
                            : item.id === tab.id),
                      )
                      .map((item) => item.id),
                  ),
              }}
            >
              <div className={styles.tab} data-active={selected?.id === tab.id}>
                {renaming === tab.id ? (
                  <input
                    aria-label={t("terminal.rename", "Rename terminal")}
                    autoFocus
                    maxLength={64}
                    value={title}
                    onChange={(event) => setTitle(event.target.value)}
                    onBlur={rename}
                    onKeyDown={(event) => {
                      if (event.key === "Enter") event.currentTarget.blur();
                      if (event.key === "Escape") setRenaming("");
                    }}
                  />
                ) : (
                  <button
                    className={styles.tabLabel}
                    role="tab"
                    aria-selected={selected?.id === tab.id}
                    title={tab.cwd}
                    onDoubleClick={() => {
                      setRenaming(tab.id);
                      setTitle(tab.title);
                    }}
                    onClick={() => {
                      setActive(tab.id);
                    }}
                  >
                    <TerminalSquare size={15} aria-hidden="true" />
                    <span>
                      {tab.title} {index + 1}
                    </span>
                  </button>
                )}
                <button
                  disabled={busy}
                  aria-label={`${t("terminal.close", "Close terminal")} ${
                    index + 1
                  }`}
                  onClick={() => closeTabs([tab.id])}
                >
                  <X size={12} />
                </button>
              </div>
            </Dropdown>
          ))}
        </div>
        <button
          disabled={busy || tabs.length >= 8}
          aria-label={t("terminal.new", "New terminal")}
          title={t("terminal.new", "New terminal")}
          onClick={add}
        >
          <Plus size={16} />
        </button>
        {open && selected?.exited && (
          <button
            disabled={busy}
            aria-label={t("terminal.restart", "Restart terminal")}
            title={t("terminal.restart", "Restart terminal")}
            onClick={restart}
          >
            <RotateCw size={14} />
          </button>
        )}
        <button
          className={styles.collapse}
          aria-label={t("terminal.hide", "Hide terminal panel")}
          title={t("terminal.hide", "Hide terminal panel")}
          onClick={() => setOpen(false)}
        >
          <X size={16} />
        </button>
      </div>
      {open && (
        <>
          {error && (
            <div role="alert" className={styles.status}>
              {error.message}
              <button
                aria-label={t("common.close", "Close")}
                onClick={() => setError(undefined)}
              >
                <X size={12} />
              </button>
            </div>
          )}
          {selected ? (
            <TerminalBoundary identity={selected.id}>
              <TerminalView
                key={selected.id}
                terminal={selected}
                api={io}
                isDark={isDark}
                onExit={markExited}
              />
            </TerminalBoundary>
          ) : (
            <div className={styles.empty}>
              <button disabled={busy} onClick={add}>
                <Plus size={16} />
                {t("terminal.new", "New terminal")}
              </button>
            </div>
          )}
        </>
      )}
    </section>
  );
}
