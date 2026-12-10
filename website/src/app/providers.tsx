"use client";

import { useEffect, useState, type ReactNode } from "react";
import { I18nextProvider } from "react-i18next";
import { i18n } from "@/i18n";
import { SiteLanguageProvider } from "@/i18n/SiteLanguageContext";
import { SiteConfigProvider } from "@/config-context";
import { ScrollToTop } from "@/components/ScrollToTop";
import { loadSiteConfig, type SiteConfig } from "@/config";
import { GA_ID, loadGoogleAnalytics } from "@/lib/analytics";

/**
 * Client-side provider stack (replaces the old main.tsx + App.tsx wiring).
 * The site config is baked in at build time via `initialConfig` and refreshed
 * at runtime as a safety net; Google Analytics loads after `window.load`.
 */
export function Providers({
  initialConfig,
  children,
}: {
  initialConfig: SiteConfig;
  children: ReactNode;
}) {
  const [config, setConfig] = useState<SiteConfig>(initialConfig);

  useEffect(() => {
    const handleLoad = () => loadGoogleAnalytics(GA_ID);
    if (document.readyState === "complete") {
      handleLoad();
    } else {
      window.addEventListener("load", handleLoad, { once: true });
    }
    return () => window.removeEventListener("load", handleLoad);
  }, []);

  useEffect(() => {
    loadSiteConfig()
      .then((loaded) => setConfig(loaded))
      .catch(() => {
        /* keep build-time config */
      });
  }, []);

  return (
    <I18nextProvider i18n={i18n}>
      <SiteConfigProvider config={config}>
        <ScrollToTop />
        <SiteLanguageProvider>{children}</SiteLanguageProvider>
      </SiteConfigProvider>
    </I18nextProvider>
  );
}
