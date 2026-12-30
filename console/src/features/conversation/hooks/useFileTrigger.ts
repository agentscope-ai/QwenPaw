import { useEffect, useMemo, useState } from "react";
import { createFileTrigger } from "../components/composer/fileTrigger";
import { listenForProjectDirectoryChanges } from "../../project-directory/projectDirectoryChangeEvent";
import {
  agentFilesScopeKey,
  sessionFilesScopeKey,
} from "../../files-workspace/filesWorkspaceScope";

export function useFileTrigger(
  agentId: string,
  settingsId: string,
  chatId?: string,
) {
  const [revision, setRevision] = useState(0);
  useEffect(
    () =>
      listenForProjectDirectoryChanges((key) => {
        if (
          key === agentFilesScopeKey(agentId) ||
          key === sessionFilesScopeKey(agentId, settingsId)
        )
          setRevision((value) => value + 1);
      }),
    [agentId, settingsId],
  );
  return useMemo(
    () => ({
      ...createFileTrigger({ agentId, settingsId, chatId }),
      id: `files:${revision}`,
    }),
    [agentId, settingsId, chatId, revision],
  );
}
