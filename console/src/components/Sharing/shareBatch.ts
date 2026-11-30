import { ApiRequestError } from "../../api/request";

export interface ShareFailure {
  userId: string;
  error: unknown;
}

export function shareFailureText(error: unknown): string {
  if (error instanceof ApiRequestError) {
    if (error.status === 401) return "登录状态已失效，请重新登录";
    if (error.status === 403) return "当前无权向此用户授权";
    if (error.status === 404) return "用户或分享内容已不可用";
    if (error.status === 409) return "分享条件已变化，请重新检查权限";
  }
  return "请求未完成，请检查网络后重试";
}

/** 逐项沿用原授权接口，保留部分成功结果，重试只发送失败对象。 */
export async function shareWithPeople(
  userIds: string[],
  grant: (userId: string) => Promise<unknown>,
  options: {
    onProgress?: (completed: number, total: number) => void;
    stopOnError?: (error: unknown) => boolean;
  } = {},
): Promise<{ succeeded: string[]; failed: ShareFailure[] }> {
  const unique = [...new Set(userIds)];
  const succeeded: string[] = [];
  const failed: ShareFailure[] = [];
  for (const [index, userId] of unique.entries()) {
    try {
      await grant(userId);
      succeeded.push(userId);
    } catch (error) {
      failed.push({ userId, error });
      if (options.stopOnError?.(error)) {
        failed.push(
          ...unique.slice(index + 1).map((id) => ({ userId: id, error })),
        );
        options.onProgress?.(index + 1, unique.length);
        break;
      }
    }
    options.onProgress?.(index + 1, unique.length);
  }
  return { succeeded, failed };
}
