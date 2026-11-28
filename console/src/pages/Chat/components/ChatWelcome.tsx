import type { CSSProperties, ReactElement, ReactNode } from "react";
import { ArrowUpRight, Sparkles } from "lucide-react";
import {
  DEFAULT_WELCOME_LAYOUT,
  isWelcomeBackgroundColor,
  type WelcomeBackground,
  type WelcomeLayout,
} from "@/api/modules/welcomeAppearance";
import { useTheme } from "@/contexts/ThemeContext";
import styles from "./ChatWelcome.module.less";

export function ChatWelcome({
  greeting,
  description,
  avatar,
  prompts,
  layout,
  background,
  onSubmit,
}: {
  greeting?: ReactNode;
  description?: ReactNode;
  avatar?: ReactNode;
  prompts?: (
    | string
    | { label?: ReactNode; value: string; icon?: ReactElement }
  )[];
  layout?: WelcomeLayout | null;
  background?: WelcomeBackground | null;
  onSubmit?: (data: { query: string }) => void;
}) {
  const { isDark } = useTheme();
  const backgroundStyle = background?.[isDark ? "dark" : "light"];
  const customColor =
    backgroundStyle && isWelcomeBackgroundColor(backgroundStyle)
      ? backgroundStyle
      : undefined;
  const backgroundVariables = customColor
    ? ({ "--welcome-background-color": customColor } as CSSProperties)
    : undefined;
  const arrangement = layout ?? DEFAULT_WELCOME_LAYOUT;
  const showAvatar = arrangement.show_avatar && Boolean(avatar);
  return (
    <section
      className={styles.welcome}
      data-background={customColor ? "custom" : backgroundStyle}
      style={backgroundVariables}
      data-align={arrangement.alignment}
      data-stack={arrangement.stacking}
      data-greeting-size={arrangement.greeting_size}
      data-spacing={arrangement.spacing}
    >
      <div className={styles.intro}>
        {showAvatar && (
          <div className={styles.avatar} data-size={arrangement.avatar_size}>
            {typeof avatar === "string" ? <img src={avatar} alt="" /> : avatar}
          </div>
        )}
        <div className={styles.copy}>
          <div className={styles.greeting} role="heading" aria-level={2}>
            {greeting}
          </div>
          {description && <p>{description}</p>}
        </div>
      </div>
      {!!prompts?.length && (
        <div className={styles.prompts}>
          {prompts.map((item) => {
            const prompt = typeof item === "string" ? { value: item } : item;
            return (
              <button
                key={prompt.value}
                type="button"
                data-press
                disabled={!onSubmit}
                onClick={() => onSubmit?.({ query: prompt.value })}
              >
                {prompt.icon ?? <Sparkles size={17} aria-hidden="true" />}
                <span>{prompt.label || prompt.value}</span>
                <ArrowUpRight size={16} aria-hidden="true" />
              </button>
            );
          })}
        </div>
      )}
    </section>
  );
}
