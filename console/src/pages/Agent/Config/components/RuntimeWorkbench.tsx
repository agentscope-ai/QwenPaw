import { useLayoutEffect, useRef, type ReactNode } from "react";
import { Tabs } from "@agentscope-ai/design";
import { motion, useReducedMotion } from "motion/react";
import { useTranslation } from "react-i18next";
import styles from "./RuntimeWorkbench.module.less";

const groups = [
  { id: "workspace", keys: ["reactAgent"] },
  { id: "execution", keys: ["agentLoop", "toolExecutionLevel"] },
  { id: "recovery", keys: ["llmRetry", "llmRateLimiter"] },
  { id: "context", keys: ["lightContext"] },
  { id: "memory", keys: ["remeLightMemory", "embeddingModel"] },
];

export function RuntimeWorkbench({
  items = [],
  searchOrigin,
  initialKey,
  onNavigate,
  onSectionChange,
}: {
  searchOrigin?: { current: Element | null };
  items: { key: string; children?: ReactNode }[];
  initialKey?: string | null;
  onNavigate: () => Promise<boolean>;
  onSectionChange: (key: string) => void;
}) {
  const { t } = useTranslation();
  const root = useRef<HTMLDivElement>(null);
  // Both search entry points mark the resolved field after tabs and
  // disclosures open. Follow that signal once, without taking over scrolling.
  useLayoutEffect(() => {
    const container = root.current;
    if (!container) return;
    let waiting: MutationObserver | undefined;
    let timer: ReturnType<typeof setTimeout> | undefined;
    function cancel() {
      waiting?.disconnect();
      waiting = undefined;
      clearTimeout(timer);
    }
    const observer = new MutationObserver((changes) => {
      for (const { target } of changes) {
        if (!(target instanceof HTMLElement)) continue;
        cancel();
        if (
          !target.matches('[data-search-highlight="true"]') ||
          !container.contains(target)
        )
          continue;
        const source = searchOrigin?.current ?? document.activeElement;
        const handoff = () => {
          const active = document.activeElement;
          if (
            target.dataset.searchHighlight !== "true" ||
            !container.contains(target) ||
            (active !== source &&
              !(active === document.body && !source?.isConnected))
          ) {
            cancel();
            return;
          }
          const row =
            target.closest<HTMLElement>("[data-setting-block]") ?? target;
          const editor = Array.from(
            row.querySelectorAll<HTMLElement>(
              'input:not([type="hidden"]),textarea,[role="switch"],[role="slider"],select,[data-runtime-primary],button[aria-expanded][aria-label]',
            ),
          ).find(
            (control) =>
              control.tabIndex >= 0 &&
              !control.matches(':disabled,[aria-disabled="true"]') &&
              !control.closest('[hidden],[aria-hidden="true"],[inert]') &&
              control.getClientRects().length > 0,
          );
          if (!editor) {
            if (!waiting && row.querySelector('[aria-busy="true"]')) {
              // Observe only the pending row, never the whole page's renders.
              waiting = new MutationObserver(handoff);
              waiting.observe(row, {
                childList: true,
                subtree: true,
                attributeFilter: ["aria-busy"],
              });
            } else if (!row.querySelector('[aria-busy="true"]')) cancel();
            return;
          }
          cancel();
          editor.focus({ preventScroll: true });
        };
        // Compact Select queues a refocus on pointer selection.
        if (
          source?.matches('[role="combobox"]') &&
          !container.contains(source)
        ) {
          timer = setTimeout(handoff, 0);
        } else handoff();
      }
    });
    observer.observe(container, {
      subtree: true,
      attributeFilter: ["data-search-highlight"],
    });
    return () => {
      cancel();
      observer.disconnect();
    };
  }, [searchOrigin]);
  const reduced = useReducedMotion();
  const active =
    groups.find((group) => group.keys.includes(initialKey || "")) || groups[0];
  return (
    <div ref={root}>
      <Tabs
        className={styles.workbench}
        activeKey={active.id}
        onChange={async (id) => {
          const target = groups.find((group) => group.id === id);
          if (target && (await onNavigate())) onSectionChange(target.keys[0]);
        }}
        items={groups.map(({ id, keys }) => ({
          key: id,
          label: <span data-settings-tab={id}>{t(`runtimeDesign.${id}`)}</span>,
          children: (
            <motion.div
              data-settings-target={`runtimeDesign.${id}`}
              className={styles.modules}
              initial={false}
              animate={{ opacity: active.id === id ? 1 : 0 }}
              transition={{ duration: reduced ? 0 : 0.15 }}
            >
              {items
                .filter(
                  (item) =>
                    keys.includes(item.key) ||
                    (id === "memory" &&
                      !groups.some((group) => group.keys.includes(item.key))),
                )
                .map((item) => (
                  <section
                    key={item.key}
                    data-runtime-key={item.key}
                    data-settings-target={`runtime:${item.key}`}
                    className={styles.module}
                  >
                    {item.children}
                  </section>
                ))}
            </motion.div>
          ),
        }))}
      />
    </div>
  );
}
