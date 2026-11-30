import styles from "./index.module.less";

/** Decorative mark; the adjoining product name supplies the accessible label. */
export default function BrandMark({
  size = 32,
  className,
}: {
  size?: number;
  className?: string;
}) {
  return (
    <img
      src="/weldon-mark.svg"
      alt=""
      aria-hidden="true"
      width={size}
      height={size}
      className={[styles.mark, className].filter(Boolean).join(" ")}
    />
  );
}
