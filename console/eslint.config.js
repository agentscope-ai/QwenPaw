import js from "@eslint/js";
import globals from "globals";
import reactHooks from "eslint-plugin-react-hooks";
import reactRefresh from "eslint-plugin-react-refresh";
import tseslint from "typescript-eslint";

export default tseslint.config(
  { ignores: ["dist", "dist-tauri", "src-tauri/target"] },
  {
    extends: [js.configs.recommended, ...tseslint.configs.recommended],
    files: ["**/*.{ts,tsx}"],
    languageOptions: {
      ecmaVersion: 2020,
      globals: globals.browser,
    },
    plugins: {
      "react-hooks": reactHooks,
      "react-refresh": reactRefresh,
    },
    rules: {
      ...reactHooks.configs.recommended.rules,
      "react-refresh/only-export-components": [
        "warn",
        { allowConstantExport: true },
      ],
    },
  },
  {
    files: ["src/**/*.{ts,tsx}"],
    ignores: [
      "src/utils/openExternalLink.ts",
      "src/utils/communityAuthorization.ts",
      "src/utils/openHtmlFile.ts",
      // PR #8982 migrates this existing call to the shared helper.
      "src/pages/Settings/PluginManager/index.tsx",
      // This unreferenced legacy page opens an internal PawApp route.
      "src/pages/Settings/PawApps/index.tsx",
    ],
    rules: {
      "no-restricted-syntax": [
        "error",
        {
          selector:
            "CallExpression[callee.object.name='window'][callee.property.name='open']",
          message:
            "Use openExternalLink, or keep popup/blob handling in its dedicated utility.",
        },
      ],
    },
  },
);
