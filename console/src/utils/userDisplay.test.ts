import { expect, it } from "vitest";
import { userDisplayName, userIdentityLabel } from "./userDisplay";

it("prefers a trimmed nickname while preserving the login name for identification", () => {
  const user = { display_name: " 张三 ", username: "zhangsan" };
  expect(userDisplayName(user)).toBe("张三");
  expect(userIdentityLabel(user)).toBe("张三（zhangsan）");
});

it("keeps existing accounts readable when no nickname is configured", () => {
  expect(userDisplayName({ display_name: " ", username: "admin" })).toBe(
    "admin",
  );
  expect(userIdentityLabel({ display_name: "admin", username: "admin" })).toBe(
    "admin",
  );
  expect(userDisplayName({}, "未知用户")).toBe("未知用户");
});
