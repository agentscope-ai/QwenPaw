import { useCallback, useEffect, useRef, useState } from "react";
import { getAccessSessionGeneration } from "../../../api/authSession";
import { ApiRequestError } from "../../../api/request";

export function userGroupError(error: unknown) {
  return error instanceof ApiRequestError
    ? error.message
    : "操作未完成，请稍后重试；如仍失败，请联系管理员。";
}

export function useUserGroupMutation() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const pending = useRef(false);
  const active = useRef(true);
  const generation = useRef(getAccessSessionGeneration()).current;
  useEffect(() => {
    active.current = true;
    return () => {
      active.current = false;
    };
  }, []);
  const run = useCallback(
    async <T>(operation: () => Promise<T>, onSuccess: (result: T) => void) => {
      const current = () =>
        active.current && generation === getAccessSessionGeneration();
      if (pending.current || !current()) return;
      pending.current = true;
      setBusy(true);
      setError("");
      try {
        const result = await operation();
        if (current()) onSuccess(result);
      } catch (failure) {
        if (current()) setError(userGroupError(failure));
      } finally {
        pending.current = false;
        if (current()) setBusy(false);
      }
    },
    [generation],
  );
  return { busy, error, run, clearError: () => setError("") };
}
