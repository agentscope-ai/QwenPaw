import { Alert, type AlertProps } from "antd";
import styles from "./PluginNotice.module.less";

/** A single recovery action stays with the dependency it resolves. */
export function PluginNotice({ className = "", ...props }: AlertProps) {
  return (
    <Alert
      showIcon
      type="info"
      {...props}
      className={styles.notice + " " + className}
    />
  );
}
