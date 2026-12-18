import { communityConnectionApi } from "../../api/modules/community";
import {
  hostedPlatformBaseUrl,
  isHostedConsole,
  platformAccessApi,
  type PlatformConnection,
} from "./api";

let pending: {
  accountId: string;
  platformUrl: string;
  promise: Promise<void>;
} | null = null;

/** Share the hosted Platform session with the community connection once. */
export function syncHostedCommunityAccount(
  connection: PlatformConnection | null,
): Promise<void> {
  const platformUrl = hostedPlatformBaseUrl();
  if (
    !isHostedConsole ||
    !platformUrl ||
    !connection?.logged_in ||
    !connection.account_id
  ) {
    return Promise.resolve();
  }
  const accountId = connection.account_id;
  if (
    pending &&
    pending.accountId === accountId &&
    pending.platformUrl === platformUrl
  ) {
    return pending.promise;
  }
  const promise = (async () => {
    const status = await communityConnectionApi.status();
    if (
      status.managed_by_platform &&
      status.status === "connected" &&
      status.account?.id === accountId &&
      status.platform_url === platformUrl
    ) {
      return;
    }
    const session = await platformAccessApi.communitySession();
    if (!session?.access_token || !session.refresh_token) {
      throw new Error("invalid_platform_session");
    }
    await communityConnectionApi.connectPlatform({
      ...session,
      platform_url: platformUrl,
    });
  })().finally(() => {
    if (pending?.promise === promise) pending = null;
  });
  pending = { accountId, platformUrl, promise };
  return promise;
}
