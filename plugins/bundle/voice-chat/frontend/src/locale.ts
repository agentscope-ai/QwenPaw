import en from "./en.json";
import zh from "./zh.json";

export function useTranslation() {
  const strings = window.QwenPaw.host.useLocale().startsWith("zh") ? zh : en;
  function t(key: string, values?: Record<string, string | number>): string {
    let value: unknown = strings;
    for (const part of key.split(".")) {
      if (!value || typeof value !== "object") return key;
      value = (value as Record<string, unknown>)[part];
    }
    return typeof value === "string"
      ? value.replace(/{{(\w+)}}/g, (_, name) => String(values?.[name] ?? ""))
      : key;
  }
  return { t };
}
