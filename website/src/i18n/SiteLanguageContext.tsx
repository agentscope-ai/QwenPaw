import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useState,
  type ReactNode,
} from "react";
import { i18n, LANG_KEY, type Lang } from "@/i18n";

/**
 * The visitor's preferred language, from `?lang=` or localStorage. A pure
 * read, so a component can tell whether the prerendered English content is
 * about to be replaced by Chinese.
 */
export function getPreferredLang(): Lang {
  const urlLang = new URLSearchParams(window.location.search).get("lang");
  if (urlLang === "en" || urlLang === "zh") {
    return urlLang;
  }
  return localStorage.getItem(LANG_KEY) === "zh" ? "zh" : "en";
}

/**
 * Read the visitor's preferred language from `?lang=` or localStorage.
 * Only ever called inside an effect (client), never during render, so static
 * export can prerender a deterministic English first paint.
 */
function readStoredLang(): Lang {
  const urlLang = new URLSearchParams(window.location.search).get("lang");
  if (urlLang === "en" || urlLang === "zh") {
    localStorage.setItem(LANG_KEY, urlLang);
  }
  return getPreferredLang();
}

export type SiteLanguageContextValue = {
  lang: Lang;
  toggleLang: () => void;
};

const SiteLanguageContext = createContext<SiteLanguageContextValue | null>(
  null,
);

export function SiteLanguageProvider({ children }: { children: ReactNode }) {
  // Prerendered as English (canonical). The real language is resolved after
  // mount so `window`/`localStorage` are never touched during SSG.
  const [lang, setLang] = useState<Lang>("en");

  useEffect(() => {
    setLang(readStoredLang());
  }, []);

  useEffect(() => {
    void i18n.changeLanguage(lang);
    document.documentElement.lang = lang === "zh" ? "zh-CN" : "en";
  }, [lang]);

  const toggleLang = useCallback(() => {
    setLang((prev) => {
      const next: Lang = prev === "zh" ? "en" : "zh";
      localStorage.setItem(LANG_KEY, next);
      return next;
    });
  }, []);

  const value: SiteLanguageContextValue = { lang, toggleLang };

  return (
    <SiteLanguageContext.Provider value={value}>
      {children}
    </SiteLanguageContext.Provider>
  );
}

export function useSiteLanguage(): SiteLanguageContextValue {
  const ctx = useContext(SiteLanguageContext);
  if (!ctx) {
    throw new Error(
      "useSiteLanguage must be used within <SiteLanguageProvider>",
    );
  }
  return ctx;
}
