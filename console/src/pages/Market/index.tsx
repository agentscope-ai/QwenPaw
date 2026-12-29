import { useLayoutEffect, useRef } from "react";
import layout from "@/components/extensions/ExtensionLayout.module.less";
import { useSearchParams } from "react-router-dom";
import { MarketplaceHeader } from "./components/MarketplaceHeader";
import CommunityPage from "./Community";
import AppCenterPage from "../AppCenter";
import PluginManagerPage from "../Settings/PluginManager";
import { InstallQueuePanel, MarketPanel } from "../Settings/Market/MarketPanel";
import {
  useMarketInstall,
  type InstallTarget,
} from "../Settings/Market/useMarketInstall";
import { useAgentStore } from "../../stores/agentStore";
import styles from "./index.module.less";

function getSkillMarketTarget(value: string | null): InstallTarget {
  return value === "pool" ? "pool" : "workspace";
}

export default function MarketplacePage() {
  const [searchParams] = useSearchParams();
  const tab = searchParams.get("tab");
  const frame = useRef<HTMLDivElement>(null);
  const switching = useRef(false);

  // Each section mounts its own header. Preserve the native radio group's
  // arrow navigation without stealing focus on pointer clicks or history.
  useLayoutEffect(() => {
    if (!switching.current) return;
    switching.current = false;
    if (document.activeElement !== document.body) return;
    const selected = frame.current?.querySelector<HTMLInputElement>(
      "[data-market-tabs] input:checked",
    );
    selected?.focus({ preventScroll: true });
    selected?.closest("label")?.scrollIntoView?.({
      block: "nearest",
      inline: "nearest",
    });
  }, [tab]);

  const selectedAgent = useAgentStore((state) => state.selectedAgent);
  const install = useMarketInstall({ selectedAgent });

  const queue = install.queue.length > 0 && (
    <InstallQueuePanel
      queue={install.queue}
      reveal={install.reveal}
      docked={tab === "skills"}
      onClearCompleted={install.clearFinished}
      onCancel={install.cancel}
      onRetry={install.retry}
    />
  );
  let content = <AppCenterPage />;
  if (tab === "community") {
    content = <CommunityPage />;
  } else if (tab === "plugins") {
    content = <PluginManagerPage />;
  } else if (tab === "skills") {
    content = (
      <div className={styles.page}>
        <MarketplaceHeader activeSection="skills" />
        <MarketPanel
          installTarget={getSkillMarketTarget(searchParams.get("target"))}
          install={install}
        />
      </div>
    );
  }
  return (
    <div
      ref={frame}
      onKeyDownCapture={(event) => {
        switching.current =
          event.key.startsWith("Arrow") &&
          event.target instanceof HTMLInputElement &&
          !!event.target.closest("[data-market-tabs]");
      }}
      data-settings-frame=""
      className={`${layout.workspace} ${
        install.queue.length ? layout.withTasks : ""
      }`}
    >
      {content}
      {queue}
    </div>
  );
}
