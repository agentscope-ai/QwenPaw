import { useEffect, useRef, useState, type ReactNode } from "react";
import { Group, Panel, Separator, usePanelRef } from "react-resizable-panels";
import { useTranslation } from "react-i18next";
import { terminalGroup } from "./terminalIdentity";
import type { TerminalScope } from "./terminalApi";
import { lazyWithRetry } from "../../utils/lazyWithRetry";
import { TerminalBoundary } from "./TerminalBoundary";
import styles from "./TerminalDock.module.less";

const Dock = lazyWithRetry(() => import("./TerminalDockContent"));

export default function TerminalDock({
  children,
  scope,
  isDark,
  open,
  setOpen,
}: {
  children: ReactNode;
  scope: TerminalScope;
  isDark: boolean;
  open: boolean;
  setOpen: (open: boolean) => void;
}) {
  const group = terminalGroup(scope.agentId, scope.sessionId);
  const { t } = useTranslation();
  const panelRef = usePanelRef();
  const [opened, setOpened] = useState(open);
  useEffect(() => {
    if (open) setOpened(true);
  }, [open]);
  const [height] = useState(() => {
    try {
      return Number(sessionStorage.getItem("qwenpaw-terminal-height")) || 250;
    } catch {
      return 250;
    }
  });
  const heightRef = useRef(height);
  useEffect(() => {
    if (open) panelRef.current?.resize(heightRef.current);
    else panelRef.current?.collapse();
  }, [open, panelRef]);
  return (
    <Group orientation="vertical" className={styles.layout} disabled={!open}>
      <Panel id="conversation" minSize="30%" className={styles.chat}>
        {children}
      </Panel>
      {open && (
        <Separator
          className={styles.separator}
          aria-label={t("terminal.resize", "Resize terminal")}
        />
      )}
      <Panel
        id="terminal"
        panelRef={panelRef}
        collapsible
        collapsedSize={0}
        defaultSize={0}
        minSize={130}
        maxSize="65%"
        onResize={(size, _id, previous) => {
          if (
            open &&
            size.inPixels >= 130 &&
            previous &&
            previous.inPixels >= 130
          ) {
            heightRef.current = size.inPixels;
            try {
              sessionStorage.setItem(
                "qwenpaw-terminal-height",
                String(size.inPixels),
              );
            } catch {
              /* Optional preference. */
            }
          }
          if (
            open &&
            size.inPixels === 0 &&
            previous &&
            previous.inPixels >= 130
          ) {
            setOpen(false);
          }
        }}
      >
        {(open || opened) && (
          <TerminalBoundary
            identity={group}
            open={open}
            onHide={() => setOpen(false)}
          >
            <Dock
              key={group}
              group={group}
              scope={scope}
              isDark={isDark}
              open={open}
              setOpen={setOpen}
            />
          </TerminalBoundary>
        )}
      </Panel>
    </Group>
  );
}
