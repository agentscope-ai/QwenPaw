import { settingsOrigin } from "../../../SettingsCenter/settingsOrigin";
import type { ReactNode } from "react";
import { Tabs, type TabsProps } from "@agentscope-ai/design";
import { useTranslation } from "react-i18next";
import { useNavigate, useSearchParams, useLocation } from "react-router-dom";
import { PageHeader } from "@/components/PageHeader";
import styles from "./index.module.less";

export type MarketplaceSection = "apps" | "plugins" | "skills" | "community";

const SECTION_PATHS: Record<MarketplaceSection, string> = {
  community: "/market?tab=community",
  apps: "/market",
  plugins: "/market?tab=plugins",
  skills: "/market?tab=skills",
};

interface MarketplaceHeaderProps {
  activeSection: MarketplaceSection;
  extra?: ReactNode;
}

// Spark Tabs doesn't forward tabIndex to its segmented group. Only the
// checked native radio handles arrow keys and should be a Tab stop.
function setRadioTabStop(node: HTMLDivElement | null) {
  const group = node?.querySelector<HTMLElement>('[role="radiogroup"]');
  if (group?.querySelector('input[type="radio"]:checked')) group.tabIndex = -1;
}

export function MarketplaceHeader({
  activeSection,
  extra,
}: MarketplaceHeaderProps) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { pathname, state } = useLocation();
  const [searchParams] = useSearchParams();
  const items: TabsProps["items"] = [
    { key: "apps", label: t("nav.apps", "Apps") },
    { key: "plugins", label: t("nav.plugins", "Plugins") },
    { key: "skills", label: t("nav.skills", "Skills") },
    { key: "community", label: t("communityCompose.nav", "Community") },
  ];

  const handleChange = (section: string) => {
    const path = SECTION_PATHS[section as MarketplaceSection].replace(
      "/market",
      pathname.startsWith("/settings/") ? "/settings/marketplace" : "/market",
    );
    const target = searchParams.get("target");
    const targetSuffix =
      target === "pool" || target === "workspace"
        ? `${path.includes("?") ? "&" : "?"}target=${target}`
        : "";
    navigate(`${path}${targetSuffix}`, {
      state: pathname.startsWith("/settings/") ? settingsOrigin(state) : null,
    });
  };

  return (
    <div className={styles.frame} data-settings-frame="">
      <PageHeader
        className={styles.header}
        current={t("nav.marketplace", "Extension")}
        center={
          <div
            ref={setRadioTabStop}
            className={styles.navigation}
            data-market-tabs=""
          >
            <Tabs
              className={styles.sectionSwitch}
              activeKey={activeSection}
              items={items}
              onChange={handleChange}
              type="segmented"
            />
          </div>
        }
      />
      {extra && <div className={styles.actions}>{extra}</div>}
    </div>
  );
}
