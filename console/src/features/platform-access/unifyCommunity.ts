import { create } from "zustand";
import { communityConnectionApi } from "../../api/modules/community";
import { notifyInboxChanged } from "../../utils/inboxEvents";
import {
  hostedPlatformBaseUrl,
  isHostedConsole,
  platformAccessApi,
  type PlatformConnection,
} from "./api";

export const COMMUNITY_ACCOUNT_CHANGED_EVENT =
  "qwenpaw:community-account-changed";

export type CommunityBridgeStatus = "idle" | "syncing" | "ready" | "error";

interface CommunityBridgeState {
  status: CommunityBridgeStatus;
  accountId: string | null;
  platformUrl: string | null;
  error: string | null;
}

export const useCommunityBridge = create<CommunityBridgeState>(() => ({
  status: "idle",
  accountId: null,
  platformUrl: null,
  error: null,
}));

export function notifyCommunityAccountChanged(): void {
  window.dispatchEvent(new CustomEvent(COMMUNITY_ACCOUNT_CHANGED_EVENT));
}

let pending: {
  accountId: string;
  platformUrl: string;
  promise: Promise<void>;
} | null = null;
let generation = 0;

export function resetCommunityBridge(): void {
  generation += 1;
  pending = null;
  useCommunityBridge.setState({
    status: "idle",
    accountId: null,
    platformUrl: null,
    error: null,
  });
}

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
  const current = ++generation;
  useCommunityBridge.setState({
    status: "syncing",
    accountId,
    platformUrl,
    error: null,
  });
  const promise = (async () => {
    try {
      const status = await communityConnectionApi.status();
      if (
        !(
          status.managed_by_platform &&
          status.status === "connected" &&
          status.account?.id === accountId &&
          status.platform_url === platformUrl
        )
      ) {
        const session = await platformAccessApi.communitySession();
        if (!session?.access_token || !session.refresh_token) {
          throw new Error("invalid_platform_session");
        }
        await communityConnectionApi.connectPlatform({
          ...session,
          platform_url: platformUrl,
        });
      }
      const previous = useCommunityBridge.getState();
      const changed =
        previous.status !== "ready" ||
        previous.accountId !== accountId ||
        previous.platformUrl !== platformUrl;
      if (current === generation) {
        useCommunityBridge.setState({
          status: "ready",
          accountId,
          platformUrl,
          error: null,
        });
      }
      if (changed) {
        notifyCommunityAccountChanged();
        notifyInboxChanged();
      }
    } catch (error) {
      if (current === generation) {
        useCommunityBridge.setState({
          status: "error",
          accountId,
          platformUrl,
          error: error instanceof Error ? error.message : String(error),
        });
      }
      throw error;
    }
  })();
  pending = { accountId, platformUrl, promise };
  const clear = () => {
    if (pending?.promise === promise) pending = null;
  };
  void promise.then(clear, clear);
  return promise;
}
