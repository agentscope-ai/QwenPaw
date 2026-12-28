import React, { useState } from "react";
import { PawPrint } from "lucide-react";
import styles from "./ProviderIconComponent.module.less";
import { providerIcon } from "./providerIcon";
import {
  getProviderLetterColor,
  getProviderLetter,
} from "./providerLetterIcon";

/** The default fallback URL returned by providerIcon() for unknown providers. */
const DEFAULT_FALLBACK_URL =
  "https://gw.alicdn.com/imgextra/i4/O1CN01IWnlOw1lebfpiFrIL_!!6000000004844-0-tps-100-100.jpg";

interface ProviderIconProps {
  providerId: string;
  size?: number;
  decorative?: boolean;
  loading?: "eager" | "lazy";
}

/**
 * Renders a provider icon: tries to load the CDN image first,
 * falls back to an uppercase first-letter avatar on error or for unknown providers.
 */
export const ProviderIcon: React.FC<ProviderIconProps> = ({
  providerId,
  size = 32,
  decorative = false,
  loading = "eager",
}) => {
  const rawUrl = providerIcon(providerId);
  const imageUrl = rawUrl === DEFAULT_FALLBACK_URL ? undefined : rawUrl;
  const [imageFailed, setImageFailed] = useState(false);
  const isMaritaca = providerId === "maritaca";
  const imageSize = isMaritaca ? Math.round(size * 0.9) : size;

  const borderRadius = size * 0.25;

  if (providerId === "hub-managed") {
    return (
      <PawPrint
        size={size}
        strokeWidth={1.5}
        aria-hidden="true"
        data-provider-id={providerId}
        style={{ flexShrink: 0 }}
      />
    );
  }

  if (imageUrl && !imageFailed) {
    return (
      <span
        className={styles.providerIconFrame}
        style={{
          width: size,
          height: size,
          flexShrink: 0,
        }}
      >
        <img
          src={imageUrl}
          alt={decorative ? "" : providerId}
          aria-hidden={decorative || undefined}
          className={styles.providerIcon}
          data-provider-id={providerId}
          width={imageSize}
          height={imageSize}
          loading={loading}
          decoding="async"
          style={{
            width: imageSize,
            height: imageSize,
            borderRadius: isMaritaca ? imageSize * 0.25 : borderRadius,
            objectFit: isMaritaca ? "contain" : "cover",
            objectPosition: "center",
            display: "block",
            flexShrink: 0,
          }}
          onError={() => setImageFailed(true)}
        />
      </span>
    );
  }

  const backgroundColor = getProviderLetterColor(providerId);
  const letter = getProviderLetter(providerId);
  const fontSize = size * 0.45;

  return (
    <div
      aria-hidden={decorative || undefined}
      style={{
        width: size,
        height: size,
        borderRadius,
        backgroundColor,
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        color: "var(--app-text-inverse)",
        fontSize,
        fontWeight: 600,
        fontFamily: "Inter, sans-serif",
        userSelect: "none",
        flexShrink: 0,
      }}
      title={providerId}
    >
      {letter}
    </div>
  );
};
