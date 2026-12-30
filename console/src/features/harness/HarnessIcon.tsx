import IconBase from "@ant-design/icons/es/components/IconBase";
import ClaudeFilled from "@ant-design/icons-svg/es/asn/ClaudeFilled";
import OpenAIOutlined from "@ant-design/icons-svg/es/asn/OpenAIOutlined";
import { PawPrint, SquareTerminal } from "lucide-react";

export function HarnessIcon({ id, size = 16 }: { id: string; size?: number }) {
  if (id === "codex" || id === "claude-agent") {
    return (
      <IconBase
        icon={id === "codex" ? OpenAIOutlined : ClaudeFilled}
        style={{ width: size, height: size }}
        data-harness-icon={id}
      />
    );
  }
  const Icon = id === "qwenpaw" ? PawPrint : SquareTerminal;
  return <Icon size={size} aria-hidden="true" data-harness-icon={id} />;
}
