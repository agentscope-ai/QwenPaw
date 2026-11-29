import { message } from "antd";
import { artifactsApi } from "../../api/modules/artifacts";
import { artifactIdFromDownloadUrl } from "../../features/files-workspace/fileLocator";
import {
  ambiguousArtifactName,
  uniqueConversationArtifact,
  sandboxArtifactName,
} from "./sandboxArtifactLink";

export { artifactIdFromDownloadUrl } from "../../features/files-workspace/fileLocator";

interface LinkClick {
  target: EventTarget | null;
  preventDefault(): void;
  stopPropagation(): void;
}

export function handleArtifactDownloadLink(
  event: LinkClick,
  scope?: { agentId: string; conversationId?: string },
): boolean {
  if (!(event.target instanceof Element)) return false;
  const anchor = event.target.closest<HTMLAnchorElement>("a[href]");
  if (!anchor) return false;
  if (ambiguousArtifactName(anchor.getAttribute("href") || "")) {
    event.preventDefault();
    event.stopPropagation();
    message.error("当前回复的文件引用无法唯一恢复，请在产物面板确认对应文件");
    return true;
  }
  const sandboxName = sandboxArtifactName(anchor.getAttribute("href") || "");
  if (sandboxName) {
    event.preventDefault();
    event.stopPropagation();
    if (!scope?.conversationId) {
      message.error("请在原对话中下载该产物");
      return true;
    }
    const context = { agentId: scope.agentId };
    void artifactsApi
      .list(context)
      .then(async (artifacts) => {
        const artifact = uniqueConversationArtifact(
          artifacts,
          sandboxName,
          scope.conversationId,
        );
        if (!artifact) {
          message.error("无法唯一确定该文件的版本，请在文件面板选择对应产物");
          return;
        }
        await artifactsApi.download(
          artifact.id,
          artifact.original_name,
          context,
        );
      })
      .catch(() => message.error("下载产物失败，请检查登录状态或重试"));
    return true;
  }
  const artifactId = artifactIdFromDownloadUrl(anchor.href);
  if (!artifactId) return false;
  event.preventDefault();
  event.stopPropagation();
  const download = scope
    ? artifactsApi.download(artifactId, anchor.download || "artifact", {
        agentId: scope.agentId,
      })
    : artifactsApi.download(artifactId, anchor.download || "artifact");
  void download.catch(() =>
    message.error("下载产物失败，请检查登录状态或重试"),
  );
  return true;
}
