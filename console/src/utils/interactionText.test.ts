import { afterEach, expect, it } from "vitest";
import i18n from "../i18n";
import { interactionErrorText } from "./interactionText";

afterEach(() => i18n.changeLanguage("zh"));
it("shows Chinese for legacy server errors and actionable text for unknown diagnostics", async () => {
  await i18n.changeLanguage("zh");
  expect(
    interactionErrorText(
      "Account temporarily locked. Please try again later",
      423,
    ),
  ).toContain("账号暂时锁定");
  expect(
    interactionErrorText("database connection failed: password=secret", 500),
  ).toBe("服务暂时不可用，请稍后重试；如仍失败，请联系管理员");
  expect(interactionErrorText('权限不足 - {"detail":"forbidden"}', 403)).toBe(
    "权限不足",
  );
  expect(
    interactionErrorText("private_runtime_requires_owned_access", 403),
  ).toContain("自己的对话或文件中心");
});
it("honours an explicitly selected English interface", async () => {
  await i18n.changeLanguage("en");
  expect(interactionErrorText("Not authenticated", 401)).toBe(
    "Not authenticated",
  );
});

it("explains nickname validation errors in the selected language", async () => {
  await i18n.changeLanguage("zh");
  expect(interactionErrorText("display_name_required", 400)).toBe(
    "请输入昵称，不能只包含空格",
  );
  expect(interactionErrorText("display_name_too_long", 400)).toBe(
    "昵称不能超过 128 个字符",
  );
  await i18n.changeLanguage("en");
  expect(interactionErrorText("display_name_required", 400)).toContain(
    "Enter a nickname",
  );
});

it("explains that a revoked knowledge reference prevents loading the existing conversation", async () => {
  await i18n.changeLanguage("zh");
  expect(interactionErrorText("knowledge_access_revoked", 409)).toBe(
    "此会话引用的知识访问权限已收回，可以新建会话继续。",
  );
  await i18n.changeLanguage("en");
  expect(interactionErrorText("knowledge_access_revoked", 409)).toContain(
    "Start a new conversation",
  );
});
