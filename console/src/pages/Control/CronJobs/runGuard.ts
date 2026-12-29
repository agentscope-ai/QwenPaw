import { operationScope } from "../../../utils/operationScope";
// Keep the existing key format so outstanding runs survive updates.
export async function runScope(agent: string) {
  return "qwenpaw:run:v1:" + (await operationScope(agent)) + ":";
}

export function readAttempt(key: string) {
  try {
    const value = Number(localStorage.getItem(key));
    return Number.isSafeInteger(value) && value > 0 ? value : undefined;
  } catch {
    return undefined;
  }
}

export function writeAttempt(key: string, time?: number) {
  try {
    if (time === undefined) localStorage.removeItem(key);
    else localStorage.setItem(key, String(time));
    return true;
  } catch {
    return false;
  }
}

// Hold the lock through the response. Never queue another activation.
export function withRunLock(
  key: string,
  run: () => Promise<boolean>,
  busy: () => boolean,
) {
  if (!navigator.locks) return run();
  return navigator.locks.request(key, { ifAvailable: true }, (lock) =>
    lock ? run() : busy(),
  );
}
