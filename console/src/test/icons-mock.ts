/**
 * Global stub for @agentscope-ai/icons in tests.
 * The real index.js does `import "./src/index.css"` which Node/vitest cannot handle.
 * All icons return a simple <span> stub so tests can find them via data-icon attribute.
 */
import React from "react";

const makeIcon = (name: string) =>
  function MockIcon(props: Record<string, unknown>) {
    return React.createElement("span", { "data-icon": name, ...props });
  };

// Export every icon used across the console source files
export const SparkDownLine = makeIcon("SparkDownLine");
export const SparkUpLine = makeIcon("SparkUpLine");
export const SparkCopyLine = makeIcon("SparkCopyLine");
export const SparkAttachmentLine = makeIcon("SparkAttachmentLine");
export const SparkNewChatFill = makeIcon("SparkNewChatFill");
export const SparkNewChatLine = makeIcon("SparkNewChatLine");
export const SparkHistoryLine = makeIcon("SparkHistoryLine");
export const SparkOperateLeftLine = makeIcon("SparkOperateLeftLine");
export const SparkOperateRightLine = makeIcon("SparkOperateRightLine");
export const SparkEditLine = makeIcon("SparkEditLine");
export const SparkDeleteLine = makeIcon("SparkDeleteLine");
export const SparkMarkLine = makeIcon("SparkMarkLine");
export const SparkMarkFill = makeIcon("SparkMarkFill");
export const SparkSearchLine = makeIcon("SparkSearchLine");
export const SparkPlusLine = makeIcon("SparkPlusLine");
export const SparkDragDotLine = makeIcon("SparkDragDotLine");
export const SparkCirclePlayLine = makeIcon("SparkCirclePlayLine");
export const SparkSendLine = makeIcon("SparkSendLine");
export const SparkRefreshLine = makeIcon("SparkRefreshLine");
export const SparkNextSentenceLine = makeIcon("SparkNextSentenceLine");
export const SparkPauseLine = makeIcon("SparkPauseLine");
export const SparkPlayFill = makeIcon("SparkPlayFill");
export const SparkAlertLine = makeIcon("SparkAlertLine");
export const SparkErrorCircleLine = makeIcon("SparkErrorCircleLine");
export const SparkClearLine = makeIcon("SparkClearLine");
// Language switcher icons
export const SparkChinese02Line = makeIcon("SparkChinese02Line");
export const SparkEnglish02Line = makeIcon("SparkEnglish02Line");
export const SparkJapanLine = makeIcon("SparkJapanLine");
export const SparkRusLine = makeIcon("SparkRusLine");
export const SparkPtLine = makeIcon("SparkPtLine");
// Theme toggle icons
export const SparkMoonLine = makeIcon("SparkMoonLine");
export const SparkSunLine = makeIcon("SparkSunLine");
export const SparkComputerLine = makeIcon("SparkComputerLine");
// Sidebar nav icons
export const SparkFile2Line = makeIcon("SparkFile2Line");
// Community header / post menu icons
export const SparkUserLine = makeIcon("SparkUserLine");
export const SparkDocumentLine = makeIcon("SparkDocumentLine");
export const SparkMagicNoteLine = makeIcon("SparkMagicNoteLine");
export const SparkVisableLine = makeIcon("SparkVisableLine");
export const SparkThumbsUpFill = makeIcon("SparkThumbsUpFill");
export const SparkThumbsUpLine = makeIcon("SparkThumbsUpLine");
export const SparkGithubGithubFill = makeIcon("SparkGithubGithubFill");
// DeviceAction creates these icons when the chat SDK is imported.
export const SparkCheckCircleLine = makeIcon("SparkCheckCircleLine");
export const SparkCommandLine = makeIcon("SparkCommandLine");
export const SparkHomeLine = makeIcon("SparkHomeLine");
export const SparkKeyboardLine = makeIcon("SparkKeyboardLine");
export const SparkLoadingLine = makeIcon("SparkLoadingLine");
export const SparkOtherLine = makeIcon("SparkOtherLine");
export const SparkPlaying01Line = makeIcon("SparkPlaying01Line");
export const SparkPlaying02Line = makeIcon("SparkPlaying02Line");
export const SparkSortLine = makeIcon("SparkSortLine");
export const SparkTargetLine = makeIcon("SparkTargetLine");
export const SparkTrackpadLine = makeIcon("SparkTrackpadLine");
export const SparkUndoLine = makeIcon("SparkUndoLine");
export const SparkUserCheckedLine = makeIcon("SparkUserCheckedLine");
