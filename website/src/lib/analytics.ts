export const GA_ID = "G-WTLZ23BMC2";

declare global {
  interface Window {
    dataLayer: IArguments[];
    gtag?: (...args: unknown[]) => void;
  }
}

/**
 * Events tracked before GA is ready. `window.gtag` only exists after
 * `window.load`, but prerendered pages track on first mount, so those events
 * are queued here and sent once GA is ready instead of being dropped.
 */
let pendingEvents: unknown[][] = [];

function sendEvent(...args: unknown[]) {
  if (process.env.NODE_ENV !== "production") return;
  if (typeof window === "undefined") return;

  if (window.gtag) {
    window.gtag(...args);
  } else {
    pendingEvents.push(args);
  }
}

/**
 * Load Google Analytics script asynchronously.
 * Must push `arguments` (not a rest-args Array) for gtag queue compatibility.
 * DEV skip temporarily disabled for local collect verification.
 */
export function loadGoogleAnalytics(id: string) {
  const isDev = process.env.NODE_ENV !== "production";
  if (window.gtag || isDev) {
    if (isDev) {
      console.log("[GA] Skipped in development environment");
    }
    return;
  }

  console.log("[GA] Starting to load Google Analytics...");

  window.dataLayer = window.dataLayer || [];
  // Official snippet uses Arguments object; Array rest-args break queued commands.
  window.gtag = function gtag() {
    // eslint-disable-next-line prefer-rest-params
    window.dataLayer.push(arguments);
  };

  window.gtag("js", new Date());
  window.gtag("config", id);

  // Send the events that were tracked before GA was ready.
  for (const args of pendingEvents) window.gtag(...args);
  pendingEvents = [];

  const script = document.createElement("script");
  script.src = `https://www.googletagmanager.com/gtag/js?id=${encodeURIComponent(
    id,
  )}`;
  script.async = true;

  script.onload = () => {
    console.log("[GA] Loaded successfully");
  };

  script.onerror = () => {
    console.warn("[GA] Failed to load (may be blocked)");
    delete window.gtag;
  };

  document.head.appendChild(script);
}

/** Report a SPA route change as a page view. */
export function trackPageView(pagePath: string, pageTitle?: string) {
  if (!window.gtag) return;

  window.gtag("config", GA_ID, {
    page_path: pagePath,
    ...(pageTitle ? { page_title: pageTitle } : {}),
  });
}

/**
 * Record a blog article view event. The page view itself is reported by the
 * global route tracker, so an article is never counted twice.
 */
export function trackBlogPostView(params: {
  slug: string;
  title: string;
  lang: string;
}) {
  const pagePath = `/blog/${params.slug}/`;

  sendEvent("event", "blog_view", {
    blog_slug: params.slug,
    blog_title: params.title,
    blog_lang: params.lang,
    page_path: pagePath,
  });
}

/** Fire a custom GA4 event (no-op when gtag is unavailable, e.g. DEV). */
export function trackEvent(
  eventName: string,
  params?: Record<string, string | number | boolean>,
) {
  if (!window.gtag) return;
  window.gtag("event", eventName, params);
}

/** Homepage hero “Try Now / 快速体验” → AgentScope Platform. */
export function trackHeroQuickTryClick() {
  trackEvent("hero_quick_try_click", {
    link_url: "https://platform.agentscope.io/",
    link_text: "quick_try",
    location: "home_hero",
  });
}
