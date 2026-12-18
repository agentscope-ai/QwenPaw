import { getHost, type HarnessSettingsProps } from "@qwenpaw/plugin-sdk";
import { Settings as HarnessSettings } from "../../../_shared/ui/Settings";
import { localMessages } from "./locale";

const host = getHost().host;
const React = host.React;

export function Settings(props: HarnessSettingsProps) {
  const text = localMessages(host.useLocale());
  return (
    <>
      <HarnessSettings
        {...props}
        backendId="claude-agent"
        providerName="Claude"
        text={text}
        loginMode="cli"
      />
      <p>
        <small>
          {text.cliNotice}{" "}
          <a
            href="https://code.claude.com/docs/en/legal-and-compliance"
            target="_blank"
            rel="noopener noreferrer"
          >
            {text.terms}
          </a>
        </small>
      </p>
    </>
  );
}
