import IconBase from "@ant-design/icons/es/components/IconBase";
import OpenAIOutlined from "@ant-design/icons-svg/es/asn/OpenAIOutlined";
import { PawPrint, SquareTerminal } from "lucide-react";

export function HarnessIcon({ id }: { id: string }) {
  if (id === "codex") {
    return (
      <IconBase
        icon={OpenAIOutlined}
        style={{ width: 16, height: 16 }}
        data-harness-icon={id}
      />
    );
  }
  const Icon = id === "qwenpaw" ? PawPrint : SquareTerminal;
  return <Icon size={16} aria-hidden="true" data-harness-icon={id} />;
}
