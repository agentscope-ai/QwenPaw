import { getHost } from "@qwenpaw/plugin-sdk";
import type * as ReactNS from "react";
import type * as AntdNS from "antd";
import type * as IconsNS from "@ant-design/icons";

export const qwenpaw = getHost();
export const host = qwenpaw.host as Omit<typeof qwenpaw.host, "React" | "antd" | "antdIcons"> & {
  React: typeof ReactNS;
  antd: typeof AntdNS;
  antdIcons: typeof IconsNS;
};
