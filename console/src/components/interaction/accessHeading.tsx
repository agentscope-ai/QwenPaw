import { useState } from "react";
import styles from "./AccessRecords.module.less";

export function useAccessTitle(text: string) {
  const [slot, setSlot] = useState<HTMLSpanElement | null>(null);
  return {
    title: (
      <span className={styles.heading}>
        {text}
        <span ref={setSlot} />
      </span>
    ),
    slot,
  };
}
export function tabLabel(text: string, count?: number) {
  return (
    <span className={styles.tab}>
      {text}
      {count !== undefined && <span>{count}</span>}
    </span>
  );
}
