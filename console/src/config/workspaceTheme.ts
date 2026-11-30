import type { ThemeConfig } from "antd";

/** Brand styling only: permission and application state stay outside the theme. */
export function workspaceTheme(isDark: boolean): ThemeConfig {
  const primary = isDark ? "#8bb6ff" : "#245fe5";
  const surface = isDark ? "#11233c" : "#ffffff";
  const mutedSurface = isDark ? "#172c46" : "#f7faff";
  const border = isDark ? "#2b4260" : "#e0e9f5";
  return {
    token: {
      colorPrimary: primary,
      colorInfo: primary,
      colorLink: primary,
      colorLinkHover: isDark ? "#a9c9ff" : "#174fcf",
      colorText: isDark ? "#e6efff" : "#172c4c",
      colorTextSecondary: isDark ? "#adc1dc" : "#5d7190",
      colorTextTertiary: isDark ? "#90a7c4" : "#7486a1",
      colorBgBase: surface,
      colorBgContainer: surface,
      colorBgElevated: isDark ? "#152c48" : "#ffffff",
      colorBgLayout: isDark ? "#0b1628" : "#f4f8fd",
      colorBorder: border,
      colorBorderSecondary: border,
      borderRadius: 9,
      borderRadiusLG: 14,
      controlHeight: 34,
      colorBgMask: "rgba(10, 27, 51, 0.42)",
      fontFamily:
        '-apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei", sans-serif',
    },
    components: {
      Button: {
        colorPrimary: "#245fe5",
        colorPrimaryHover: "#174fcf",
        colorPrimaryActive: "#1242b3",
        primaryColor: "#ffffff",
        primaryShadow: "0 3px 8px rgba(36, 95, 229, 0.15)",
        defaultShadow: "none",
      },
      Table: {
        headerBg: mutedSurface,
        headerColor: isDark ? "#adc1dc" : "#5d7190",
        borderColor: border,
        rowHoverBg: isDark ? "#19365a" : "#f1f6ff",
        rowSelectedBg: isDark ? "#19365a" : "#edf4ff",
      },
      Menu: {
        itemBg: "transparent",
        itemSelectedBg: isDark ? "#19365a" : "#e8f1ff",
        itemSelectedColor: primary,
        itemHoverBg: isDark ? "#172c46" : "#f0f5fc",
        itemBorderRadius: 9,
      },
      Tabs: { itemSelectedColor: primary, inkBarColor: primary },
      Modal: { contentBg: surface, headerBg: surface },
      Drawer: { colorBgElevated: surface },
      Card: { colorBgContainer: surface, headerBg: "transparent" },
      Input: { activeShadow: "0 0 0 3px rgba(36, 95, 229, 0.1)" },
      Select: { optionSelectedBg: isDark ? "#19365a" : "#edf4ff" },
    },
  };
}
