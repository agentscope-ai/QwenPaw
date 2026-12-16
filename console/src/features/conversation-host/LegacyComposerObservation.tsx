import { useLayoutEffect } from "react";
import type { LegacyComposerObservation } from "./legacyComposerState";

export function LegacyInputObservation({
  owner,
  value,
  loading,
}: {
  owner: LegacyComposerObservation;
  value: string;
  loading: boolean | string | undefined;
}) {
  useLayoutEffect(() => {
    owner.input(value, Boolean(loading));
  }, [owner, value, loading]);
  useLayoutEffect(() => () => owner.detachInput(), [owner]);
  return null;
}
