import { useEffect, useState, useSyncExternalStore } from "react";
import {
  getAccessSessionGeneration,
  subscribeAccessSessionGeneration,
} from "../api/authSession";
import { enterpriseKnowledgeApi } from "../api/modules/knowledge";
import { useAuthStore } from "../stores/authStore";
import { schedulePolling } from "../utils/polling";

/** Refresh menu eligibility without retaining another account's governance role. */
export function useEnterpriseManagementAccess(): boolean {
  const generation = useSyncExternalStore(
    subscribeAccessSessionGeneration,
    getAccessSessionGeneration,
  );
  const phase = useAuthStore((state) => state.phase);
  const mode = useAuthStore((state) => state.mode);
  const userId = useAuthStore((state) => state.user?.id);
  const role = useAuthStore((state) => state.user?.platform_role);
  const key = JSON.stringify([generation, phase, mode, userId, role]);
  const [state, setState] = useState({ key: "", allowed: false });

  useEffect(() => {
    if (phase !== "authenticated" || mode !== "multi_user" || !userId) return;
    return schedulePolling(
      async (signal) => {
        const current = () => {
          const auth = useAuthStore.getState();
          return (
            !signal.aborted &&
            generation === getAccessSessionGeneration() &&
            auth.phase === phase &&
            auth.mode === mode &&
            auth.user?.id === userId &&
            auth.user?.platform_role === role
          );
        };
        try {
          const membership = await enterpriseKnowledgeApi.membership(signal);
          if (current())
            setState({
              key,
              allowed: role === "admin" || membership.role === "manager",
            });
        } catch (error) {
          if (current()) setState({ key, allowed: false });
          throw error;
        }
      },
      { intervalMs: 30_000 },
    );
  }, [generation, key, mode, phase, role, userId]);

  return state.key === key && state.allowed;
}
