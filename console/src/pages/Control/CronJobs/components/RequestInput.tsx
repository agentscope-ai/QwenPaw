import { createPortal } from "react-dom";

import { Button, Input } from "@agentscope-ai/design";
import { useTranslation } from "react-i18next";
import styles from "./Editor.module.less";

const wrapText = (text: string) =>
  JSON.stringify(
    [{ content: [{ text, type: "text" }], role: "user" }],
    null,
    2,
  );

// Only unwrap messages that can round-trip without losing other fields.
export function readText(value: string): string | null {
  if (!value) return "";
  try {
    const input = JSON.parse(value);
    if (typeof input === "string") return input;
    if (!Array.isArray(input) || input.length !== 1) return null;
    const entry = input[0];
    if (
      entry?.role !== "user" ||
      Object.keys(entry).some((key) => !["role", "content"].includes(key)) ||
      !Array.isArray(entry.content) ||
      entry.content.length !== 1
    )
      return null;
    const block = entry.content[0];
    return block?.type === "text" &&
      typeof block.text === "string" &&
      Object.keys(block).every((key) => ["type", "text"].includes(key))
      ? block.text
      : null;
  } catch {
    return null;
  }
}

export interface RequestDraft {
  value: string;
  text: string;
  json: string;
  jsonMode: boolean;
}
interface RequestInputProps {
  draft?: RequestDraft;
  setDraft: (draft: RequestDraft) => void;
  value?: string;
  onChange?: (value: string) => void;
  id?: string;
  toolbar?: HTMLElement | null;
}

export function RequestInput({
  value = "",
  onChange,
  id,
  toolbar,
  draft,
  setDraft,
}: RequestInputProps) {
  const { t } = useTranslation();
  // Only the active mode belongs in the API field. The companion draft lives
  // above SettingsDrawer so switching between modal and sheet cannot erase it.
  const initial = readText(value);
  const {
    text,
    json: jsonDraft,
    jsonMode,
  } = draft?.value === value
    ? draft
    : { text: initial ?? "", json: value, jsonMode: initial === null };
  const emit = (nextText: string, nextJson: string, mode: boolean) => {
    const next = mode ? nextJson : nextText.trim() ? wrapText(nextText) : "";
    setDraft({ text: nextText, json: nextJson, jsonMode: mode, value: next });
    onChange?.(next);
  };
  const toggleMode = () => {
    if (jsonMode) emit(readText(jsonDraft) ?? text, jsonDraft, false);
    else
      emit(
        text,
        jsonDraft || wrapText(text || t("cronJobs.requestTextExample")),
        true,
      );
  };
  const modeButton = (
    <Button type="text" size="small" onClick={toggleMode}>
      {t(jsonMode ? "cronJobs.textMode" : "cronJobs.jsonMode")}
    </Button>
  );
  return (
    <div className={styles.request}>
      <Input.TextArea
        id={id}
        aria-label={t("cronJobs.requestInput")}
        rows={6}
        value={jsonMode ? jsonDraft : text}
        placeholder={t("cronJobs.requestTextPlaceholder")}
        style={{
          resize: "none",
          ...(jsonMode ? { fontFamily: "monospace" } : {}),
        }}
        onChange={(event) => {
          const next = event.target.value;
          if (jsonMode) emit(text, next, true);
          else
            emit(
              next,
              readText(jsonDraft) === null
                ? jsonDraft
                : next.trim()
                ? wrapText(next)
                : "",
              false,
            );
        }}
      />
      {!jsonMode && readText(jsonDraft) === null && (
        <p className={styles.hint}>{t("cronJobs.editor.jsonHint")}</p>
      )}
      {toolbar ? createPortal(modeButton, toolbar) : modeButton}
    </div>
  );
}
