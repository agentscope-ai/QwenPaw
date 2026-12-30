import { ChevronDown, ChevronUp } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { chatApi } from "../../api/modules/chat";
import FileGlyph from "./FileGlyph";
import type { FileTarget } from "./types";
import styles from "./ResponseArtifactList.module.less";

interface ResponseArtifactListProps {
  messages: unknown;
}

type ArtifactChange = "created" | "modified" | "sent";
interface ResponseArtifact {
  id: string;
  name: string;
  path: string;
  target: FileTarget;
  toolName: string;
}

const MIN_FILE_WIDTH = 320;
const GRID_GAP = 8;
const FILE_IO_TOOLS = new Set(["appendfile", "editfile", "writefile"]);
const TOOL_INPUT_TYPES = new Set([
  "tool_call",
  "plugin_call",
  "function_call",
  "mcp_call",
  "component_call",
]);
const SEND_FILE_TOOL = "sendfiletouser";
const TOOL_OUTPUT_TYPES = new Set([
  "tool_call_output",
  "plugin_call_output",
  "function_call_output",
  "mcp_call_output",
  "component_call_output",
]);
const FAILED_STATES = new Set([
  "cancelled",
  "canceled",
  "denied",
  "error",
  "failed",
  "interrupted",
  "rejected",
]);

function record(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object"
    ? (value as Record<string, unknown>)
    : null;
}

function parsedRecord(value: unknown): Record<string, unknown> | null {
  const direct = record(value);
  if (direct) return direct;
  if (typeof value !== "string") return null;
  try {
    return record(JSON.parse(value));
  } catch {
    return null;
  }
}

function firstString(
  value: Record<string, unknown>,
  keys: readonly string[],
): string {
  for (const key of keys) {
    const candidate = value[key];
    if (typeof candidate === "string" && candidate.trim()) {
      return candidate.trim();
    }
  }
  return "";
}

function contentData(
  item: Record<string, unknown>,
  index: number,
): Record<string, unknown> {
  const content = Array.isArray(item.content) ? item.content : [];
  return record(record(content[index])?.data) ?? {};
}

function mergeArtifactToolMessages(messages: unknown): unknown[] {
  if (!Array.isArray(messages)) return [];

  const merged: unknown[] = [];
  const pendingInputs = new Map<string, number[]>();
  for (const value of messages) {
    const item = record(value);
    if (!item) {
      merged.push(value);
      continue;
    }
    const type = firstString(item, ["type"]);
    const key = firstString(contentData(item, 0), ["call_id", "name"]);
    if (TOOL_INPUT_TYPES.has(type) && key) {
      const indexes = pendingInputs.get(key) ?? [];
      indexes.push(merged.length);
      pendingInputs.set(key, indexes);
      merged.push(item);
      continue;
    }
    if (TOOL_OUTPUT_TYPES.has(type) && key) {
      const indexes = pendingInputs.get(key);
      const inputIndex = indexes?.shift();
      if (inputIndex !== undefined) {
        const input = record(merged[inputIndex]);
        const inputContent = Array.isArray(input?.content) ? input.content : [];
        const outputContent = Array.isArray(item.content) ? item.content : [];
        merged[inputIndex] = {
          ...item,
          content: [...inputContent, ...outputContent.slice(0, 1)],
        };
        if (indexes?.length === 0) pendingInputs.delete(key);
        continue;
      }
    }
    merged.push(item);
  }
  return merged;
}

function normalizedToolName(name: string): string {
  return name.replace(/[^a-z\d]/gi, "").toLowerCase();
}

function targetForPath(path: string): FileTarget | null {
  const normalized = path.trim().replace(/\\/g, "/");
  // Absolute, `~` and Windows drive paths are resolved by the preview
  // endpoint, which expanduser()s and resolves them (app/routers/files.py).
  if (
    normalized.startsWith("/") ||
    normalized.startsWith("~") ||
    /^[a-z]:\//i.test(normalized)
  ) {
    return {
      source: "attachment",
      path: normalized,
      artifactUrl: chatApi.filePreviewUrl(normalized),
    };
  }

  // Anything else is a project-relative *filesystem* path. Tool paths are not
  // Markdown hrefs, so parseInternalFileLink must not be used here: it splits
  // on `#`, which drops ordinary names such as "Report #3.pdf" and retargets
  // `report#L12` onto a different file. The traversal guard it provided is
  // preserved below.
  let relative: string;
  try {
    relative = decodeURIComponent(normalized).replace(/^(?:\.\/)+/, "");
  } catch {
    return null;
  }
  if (
    !relative ||
    /^[a-z]:/i.test(relative) ||
    relative
      .split("/")
      .some((segment) => !segment || segment === "." || segment === "..")
  ) {
    return null;
  }
  return { source: "workspace", path: relative, root: "project" };
}

/**
 * Whether a ``send_file_to_user`` result actually delivered a file.
 *
 * The backend returns ``[DataBlock, TextBlock]`` on success and
 * ``[TextBlock("Error: …")]`` on failure — both with ``state=success``, so
 * the DataBlock's presence is the only reliable success signal.
 *
 * The DataBlock source shape varies with the delivery path: text files
 * arrive as ``{type: "url", url: "file://…"}`` while images are inlined as
 * ``{type: "base64", data: …}``. Keying on the block type rather than the
 * source shape keeps both covered.
 *
 * Tool results can carry a block array. Chat history carries the same blocks
 * as a JSON string. Both forms use the DataBlock success signal.
 */
function hasDeliveredFile(output: unknown): boolean {
  let blocks = output;
  if (typeof blocks === "string") {
    try {
      blocks = JSON.parse(blocks);
    } catch {
      return false;
    }
  }
  if (!Array.isArray(blocks)) return false;
  return blocks.some((block) => record(block)?.type === "data");
}

// A batch emits one tool result, not an event per action. Recognize only
// an intact JSON summary, either standalone or in the first text block.
// Adjacent text deltas may be coalesced, and saved results may be truncated.
// Do not infer changes from an ambiguous or incomplete summary.
function batchFileChanges(actions: unknown, output: unknown) {
  const steps = parsedRecord(actions);
  if (!Array.isArray(steps)) return [];
  let summary = parsedRecord(output);
  if (Array.isArray(summary)) {
    const block = record(summary[0]);
    if (block?.type !== "text") return [];
    summary = parsedRecord(block.text);
  }
  if (typeof summary?.ok !== "boolean") return [];

  const results = Array.isArray(summary.results)
    ? summary.results
    : [summary.last_step_result];
  const changes = [];
  for (const value of results) {
    const result = record(value);
    const index = result?.step;
    if (
      result?.ok !== true ||
      typeof index !== "number" ||
      !Number.isInteger(index)
    ) {
      continue;
    }
    // Control flow can skip or repeat actions. Only use an executed step's
    // literal path, never the batch definition file or a template expression.
    const action = record(steps[index]);
    if (!action) continue;
    const toolName = firstString(action, ["tool_name", "tool"]);
    if (
      toolName !== result.tool_name ||
      !FILE_IO_TOOLS.has(normalizedToolName(toolName))
    ) {
      continue;
    }
    const primary = record(action.arguments);
    const args =
      primary && Object.keys(primary).length ? primary : record(action.args);
    const path = args?.file_path;
    // The preview trims its input; never retarget a literal file name.
    if (
      typeof path === "string" &&
      path &&
      path === path.trim() &&
      !path.includes("${")
    ) {
      changes.push({ toolName, path });
    }
  }
  return changes;
}

function extractResponseArtifacts(messages: unknown): ResponseArtifact[] {
  const artifacts = new Map<string, ResponseArtifact>();
  for (const value of mergeArtifactToolMessages(messages)) {
    const item = record(value);
    if (!item) continue;
    const type = firstString(item, ["type"]);
    if (!TOOL_OUTPUT_TYPES.has(type)) continue;

    // mergeToolMessages uses [call content, result content] for a completed
    // tool entry. Reusing that shape keeps artifacts in sync with ResponseTool.
    const callData = contentData(item, 0);
    const resultData = contentData(item, 1);
    const toolName =
      firstString(callData, ["name"]) || firstString(item, ["name"]);
    const isBatch = toolName === "run_tool_batch";
    const state = (
      firstString(resultData, ["state", "status"]) ||
      firstString(item, ["state", "status"])
    ).toLowerCase();
    if (
      resultData.is_error === true ||
      item.is_error === true ||
      // A later failure marks the entire batch as an error, even when
      // earlier steps successfully changed files.
      (FAILED_STATES.has(state) && !(isBatch && state === "error"))
    ) {
      continue;
    }

    const normalized = normalizedToolName(toolName);

    if (normalized === SEND_FILE_TOOL) {
      if (!hasDeliveredFile(resultData.output)) continue;
    } else if (!isBatch && !FILE_IO_TOOLS.has(normalized)) {
      continue;
    }

    const params =
      parsedRecord(callData.arguments) ??
      parsedRecord(item.params) ??
      parsedRecord(item.arguments) ??
      {};
    const changes = isBatch
      ? batchFileChanges(params.actions, resultData.output)
      : [{ toolName, path: firstString(params, ["file_path"]) }];
    for (const change of changes) {
      const { path } = change;
      const target = targetForPath(path);
      if (!target) continue;
      // Batch paths are literal names. Both previews decode escapes, and
      // attachment paths also become part of a URL rather than a query value.
      if (
        isBatch &&
        (path.includes("%") ||
          (target.source === "attachment" && /[?#]/.test(path)))
      )
        continue;
      const name = path.replace(/\\/g, "/").split("/").pop() || "file";
      const id = `${target.source}:${target.path}`;
      artifacts.delete(id);
      artifacts.set(id, {
        id,
        name,
        path,
        target,
        toolName: change.toolName,
      });
    }
  }
  return Array.from(artifacts.values()).reverse();
}

const CHANGE_LABEL_KEY: Record<ArtifactChange, string> = {
  created: "files.artifactCreated",
  modified: "files.artifactModified",
  sent: "files.artifactSent",
};

function artifactChange(toolName?: string): ArtifactChange {
  const normalized = normalizedToolName(toolName ?? "");
  if (normalized === SEND_FILE_TOOL) return "sent";
  return normalized === "writefile" ? "created" : "modified";
}

export default function ResponseArtifactList({
  messages,
}: ResponseArtifactListProps) {
  const { t } = useTranslation();
  // This bubble re-renders on every streamed token, so keep the extraction
  // (which walks every tool output and parses each call's arguments) bound to
  // message changes rather than to render count.
  const artifacts = useMemo(
    () => extractResponseArtifacts(messages),
    [messages],
  );
  const gridRef = useRef<HTMLDivElement>(null);
  const [expanded, setExpanded] = useState(false);
  const [visibleCount, setVisibleCount] = useState(2);

  useEffect(() => {
    const grid = gridRef.current;
    if (!grid) return;

    const measure = () => {
      const width = grid.getBoundingClientRect().width || grid.clientWidth;
      const columns = Math.max(
        1,
        Math.floor((width + GRID_GAP) / (MIN_FILE_WIDTH + GRID_GAP)),
      );
      setVisibleCount(columns * 2);
    };
    measure();

    if (typeof ResizeObserver === "undefined") {
      window.addEventListener("resize", measure);
      return () => window.removeEventListener("resize", measure);
    }
    const observer = new ResizeObserver(measure);
    observer.observe(grid);
    return () => observer.disconnect();
  }, [artifacts.length]);

  if (artifacts.length === 0) return null;

  const hasOverflow = artifacts.length > visibleCount;
  const hiddenCount = Math.max(0, artifacts.length - visibleCount);
  const visibleArtifacts = expanded
    ? artifacts
    : artifacts.slice(0, visibleCount);

  return (
    <div className={styles.list} data-testid="response-artifacts">
      <div ref={gridRef} className={styles.grid}>
        {visibleArtifacts.map((artifact) => {
          const change = artifactChange(artifact.toolName);
          return (
            <button
              key={artifact.id}
              type="button"
              className={styles.file}
              title={artifact.path}
              aria-label={`${artifact.name} ${artifact.path}`}
              onClick={(event) => {
                event.preventDefault();
                event.stopPropagation();
                window.dispatchEvent(
                  new CustomEvent("qwenpaw:open-file-preview", {
                    detail: {
                      target: artifact.target,
                      trigger: event.currentTarget,
                    },
                  }),
                );
              }}
            >
              <i className={styles.icon} aria-hidden="true">
                <FileGlyph name={artifact.name} size={20} />
              </i>
              <span className={styles.details}>
                <strong>{artifact.name}</strong>
                <small title={artifact.path}>{artifact.path}</small>
              </span>
              <small className={styles.status} data-change={change}>
                {t(CHANGE_LABEL_KEY[change])}
              </small>
            </button>
          );
        })}
      </div>
      {hasOverflow && (
        <button
          type="button"
          className={styles.toggle}
          aria-expanded={expanded}
          onClick={() => setExpanded((current) => !current)}
        >
          {expanded ? (
            <>
              {t("files.artifactsCollapse")}
              <ChevronUp size={14} />
            </>
          ) : (
            <>
              {t("files.artifactsExpand", { count: hiddenCount })}
              <ChevronDown size={14} />
            </>
          )}
        </button>
      )}
    </div>
  );
}
