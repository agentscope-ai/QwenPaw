import { useEffect, useState } from "react";
import { PawAppAccessGate } from "../plugins/PawAppAccessGate";
import { installHostExternals } from "../plugins/hostExternals";
import { useRoutes } from "../plugins/registry/hooks";
import { connectAgentHost, initialHostState } from "./agentHost";

const entryPage = "/apps/pawlive";

export default function PawLiveWindow() {
  const [host, setHost] = useState(initialHostState);
  const [error, setError] = useState("");
  const Page = useRoutes().find((route) => route.path === entryPage)?.Component;

  useEffect(() => {
    installHostExternals();
    let dispose: (() => void) | undefined;
    let mounted = true;
    void connectAgentHost((value) => mounted && setHost(value)).then(
      (unlisten) => {
        if (mounted) dispose = unlisten;
        else unlisten();
      },
      (cause) => mounted && setError(String(cause)),
    );
    return () => {
      mounted = false;
      dispose?.();
    };
  }, []);

  if (host.phase !== "ready") {
    return <p role="status">{error || host.error || "正在连接 QwenPaw…"}</p>;
  }
  return (
    <PawAppAccessGate appId="pawlive" entryPage={entryPage} key={host.generation}>
      {Page ? <Page /> : <p role="status">正在加载 PawLive…</p>}
    </PawAppAccessGate>
  );
}
