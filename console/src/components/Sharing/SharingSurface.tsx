import { theme } from "antd";
import type { CSSProperties, ReactNode } from "react";

/** 使用实际主题令牌，让弹窗和下拉浮层同时支持明暗主题。 */
export function SharingSurface({
  children,
  className,
}: {
  children: ReactNode;
  className?: string;
}) {
  const { token } = theme.useToken();
  const colors = {
    "--share-color-text": token.colorText,
    "--share-color-text-secondary": token.colorTextSecondary,
    "--share-color-primary": token.colorPrimary,
    "--share-color-primary-bg": token.colorPrimaryBg,
    "--share-color-fill-quaternary": token.colorFillQuaternary,
    "--share-color-border-secondary": token.colorBorderSecondary,
  } as CSSProperties;
  return (
    <div className={className} style={colors}>
      {children}
    </div>
  );
}
