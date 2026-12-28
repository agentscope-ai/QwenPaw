import { createContext, useContext, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { ConfigProvider, Tabs, type TabsProps } from "antd";
import styles from "./ExtensionToolbar.module.less";

const Slot = createContext<{
  active?: string;
  host: HTMLDivElement | null;
} | null>(null);

// Tab panels own their queries and may stay mounted while hidden. Only the
// current panel may contribute controls beside the navigation.
export function ExtensionTabs({
  children,
  ...tabs
}: TabsProps & { children?: ReactNode }) {
  const prefix = useContext(ConfigProvider.ConfigContext).getPrefixCls("tabs");
  const [host, setHost] = useState<HTMLDivElement | null>(null);
  return (
    <Slot.Provider value={{ active: tabs.activeKey, host }}>
      <Tabs
        {...tabs}
        tabBarGutter={2}
        renderTabBar={(props, Bar) => (
          <div className={styles.bar}>
            <div className={`${styles.scope} ${prefix} ${prefix}-top`}>
              <Bar {...props} />
            </div>
            <div className={styles.slot} ref={setHost} />
          </div>
        )}
      />
      {children}
    </Slot.Provider>
  );
}

export function ExtensionControls({
  panel,
  children,
}: {
  panel: string;
  children: ReactNode;
}) {
  const slot = useContext(Slot);
  if (!slot) return <>{children}</>;
  if (!slot.host || slot.active !== panel) return null;
  return createPortal(children, slot.host);
}
