/**
 * QwenPaw branding logo (logo.png). Favicon uses qwenpaw-symbol.svg.
 */
import { BASE_URL } from "@/lib/base-path";

interface CatPawIconProps {
  size: number;
  className?: string;
}

const LOGO_SRC = `${BASE_URL}logo.png`;

export function CatPawIcon({ size, className = "" }: CatPawIconProps) {
  return (
    <img
      src={LOGO_SRC}
      alt=""
      width={size}
      height={size}
      className={className}
      style={{
        display: "block",
        margin: "0 auto",
        objectFit: "contain",
      }}
      aria-hidden
    />
  );
}
