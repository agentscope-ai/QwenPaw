// One document shares a clipboard. A newer copy or cut supersedes any
// preparation still waiting on history or clipboard permission.
let cancel: (() => void) | undefined;

export function supersedePendingCopy() {
  cancel?.();
}

export function watchPendingCopy(onCancel: () => void) {
  supersedePendingCopy();
  const release = () => {
    if (cancel !== supersede) return;
    cancel = undefined;
    document.removeEventListener("copy", supersede, true);
    document.removeEventListener("cut", supersede, true);
  };
  const supersede = () => {
    release();
    onCancel();
  };
  cancel = supersede;
  document.addEventListener("copy", supersede, true);
  document.addEventListener("cut", supersede, true);
  return release;
}
