import { createContext, useContext, useLayoutEffect, useState } from "react";
import type { ReactNode } from "react";
import { BrowserRouter } from "react-router-dom";

const NextChatActive = createContext<((active: boolean) => void) | null>(null);

/** Keep the old chat and its editor out of frames for the new URL. */
export function NextChatNavigation() {
  const setActive = useContext(NextChatActive);
  useLayoutEffect(() => {
    setActive?.(true);
    return () => setActive?.(false);
  }, [setActive]);
  return null;
}

export function ConsoleRouter({
  basename,
  children,
}: {
  basename?: string;
  children: ReactNode;
}) {
  const [active, setActive] = useState(false);
  return (
    <NextChatActive.Provider value={setActive}>
      <BrowserRouter
        basename={basename}
        useTransitions={active ? false : undefined}
      >
        {children}
      </BrowserRouter>
    </NextChatActive.Provider>
  );
}
