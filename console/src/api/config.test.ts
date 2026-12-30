import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import {
  getApiUrl,
  getApiToken,
  setAuthToken,
  clearAuthToken,
  updateBrowserSession,
} from "./config";

const setViteBase = (v: string) => vi.stubGlobal("VITE_API_BASE_URL", v);
const setToken = (v: string) => vi.stubGlobal("TOKEN", v);
let runtimeBaseMeta: HTMLMetaElement | undefined;

function setRuntimeBase(content: string) {
  runtimeBaseMeta = document.createElement("meta");
  runtimeBaseMeta.name = "qwenpaw-base-path";
  runtimeBaseMeta.content = content;
  document.head.append(runtimeBaseMeta);
}

afterEach(() => {
  vi.unstubAllGlobals();
  runtimeBaseMeta?.remove();
});

describe("getApiUrl", () => {
  let baseElement: HTMLBaseElement | undefined;

  beforeEach(() => setViteBase(""));
  afterEach(() => {
    baseElement?.remove();
    setViteBase("");
  });

  it("prepends /api prefix when base is empty", () => {
    expect(getApiUrl("/models")).toBe("/api/models");
  });

  it("auto-prepends / when path does not start with /", () => {
    expect(getApiUrl("models")).toBe("/api/models");
  });

  it("correctly concatenates when base URL is set", () => {
    setViteBase("http://localhost:8088");
    expect(getApiUrl("/models")).toBe("http://localhost:8088/api/models");
  });

  it("supports an API under a reverse-proxy path prefix", () => {
    setViteBase("/qwenpaw");
    expect(getApiUrl("/models")).toBe("/qwenpaw/api/models");
  });

  it("correctly handles nested paths", () => {
    expect(getApiUrl("/models/openai/config")).toBe(
      "/api/models/openai/config",
    );
  });

  it("uses the server-injected prefix for same-origin API requests", () => {
    baseElement = document.createElement("base");
    baseElement.href = "/app/qwenpaw/web/";
    document.head.append(baseElement);
    setRuntimeBase("/app/qwenpaw/web");
    expect(getApiUrl("/models")).toBe("/app/qwenpaw/web/api/models");
    setViteBase("http://localhost:8088");
    expect(getApiUrl("/models")).toBe("http://localhost:8088/api/models");
  });

  it("does not use a custom Console build basename as the API prefix", () => {
    baseElement = document.createElement("base");
    baseElement.href = "/custom/";
    document.head.append(baseElement);
    setRuntimeBase("");
    expect(getApiUrl("/auth/status")).toBe("/api/auth/status");
  });
});

describe("getApiToken", () => {
  beforeEach(() => {
    localStorage.clear();
    setToken("");
  });

  it("returns token from localStorage when present", () => {
    localStorage.setItem("qwenpaw_auth_token", "stored-token");
    expect(getApiToken()).toBe("stored-token");
  });

  it("falls back to TOKEN global variable when localStorage has no token", () => {
    setToken("build-time-token");
    expect(getApiToken()).toBe("build-time-token");
  });

  it("returns empty string when neither is set", () => {
    expect(getApiToken()).toBe("");
  });
});

describe("setAuthToken / clearAuthToken", () => {
  beforeEach(() => localStorage.clear());

  it("setAuthToken writes to localStorage", () => {
    setAuthToken("my-token");
    expect(localStorage.getItem("qwenpaw_auth_token")).toBe("my-token");
  });

  it("clearAuthToken clears cross-origin browser grants", async () => {
    setViteBase("http://localhost:8088");
    const request = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue(new Response());
    localStorage.setItem("qwenpaw_auth_token", "my-token");
    sessionStorage.setItem("qwenpaw_next_input:account", "private draft");
    sessionStorage.setItem("qwenpaw-next-steer:legacy", "old");
    sessionStorage.setItem("qwenpaw_next_input:account:steer", "pending");
    clearAuthToken();
    expect(sessionStorage.getItem("qwenpaw-next-steer:legacy")).toBeNull();
    expect(
      sessionStorage.getItem("qwenpaw_next_input:account:steer"),
    ).toBeNull();
    expect(sessionStorage.getItem("qwenpaw_next_input:account")).toBeNull();
    expect(localStorage.getItem("qwenpaw_auth_token")).toBeNull();
    await updateBrowserSession(async () => undefined);
    expect(request).toHaveBeenCalledWith(
      "http://localhost:8088/api/hub/pawapps/sessions",
      expect.objectContaining({ method: "DELETE", credentials: "include" }),
    );
    request.mockRestore();
    setViteBase("");
  });

  it("getApiToken returns empty string after clearAuthToken", () => {
    setToken("");
    setAuthToken("my-token");
    clearAuthToken();
    expect(getApiToken()).toBe("");
  });
});
