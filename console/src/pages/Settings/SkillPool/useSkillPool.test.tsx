import { describe, it, expect, beforeEach, vi } from "vitest";
import { renderHook, act, waitFor } from "@testing-library/react";
import rollbackJobs from "../../../../../tests/fixtures/pool-rollback.json";

// ---------------------------------------------------------------------------
// Hoisted mock refs (shared across vi.mock factories)
// ---------------------------------------------------------------------------
const hoisted = vi.hoisted(() => {
  const messageMock = {
    success: vi.fn(),
    error: vi.fn(),
    warning: vi.fn(),
    info: vi.fn(),
  };
  const apiMocks = {
    listSkillPoolSkills: vi.fn(),
    listSkillWorkspaces: vi.fn(),
    getPoolBuiltinNotice: vi.fn(),
    refreshSkillPool: vi.fn(),
    listPoolBuiltinSources: vi.fn(),
    getPoolSkill: vi.fn(),
    saveSkillPoolSkill: vi.fn(),
    createSkillPoolSkill: vi.fn(),
    deleteSkillPoolSkill: vi.fn(),
    uploadSkillPoolZip: vi.fn(),
    importPoolSkillFromHub: vi.fn(),
    downloadSkillPoolSkill: vi.fn(),
    startSkillPoolDownload: vi.fn(),
    getSkillPoolDownload: vi.fn(),
    cancelSkillPoolDownload: vi.fn(),
    updatePoolSkillAutomation: vi.fn(),
    updatePoolBuiltin: vi.fn(),
    importSelectedPoolBuiltins: vi.fn(),
    updatePoolSkillTags: vi.fn(),
    getBlockedHistory: vi.fn(),
    getSkillScanner: vi.fn(),
    batchDeletePoolSkills: vi.fn(),
  };
  const modalConfirmMock = vi.fn();
  const invalidateSkillCacheMock = vi.fn();
  const parseErrorDetailMock = vi.fn();
  const handleScanErrorMock = vi.fn().mockReturnValue(false);
  const checkScanWarningsMock = vi.fn().mockResolvedValue(undefined);
  const showScanErrorModalMock = vi.fn();
  const stableT = (k: string) => k;
  const formMock = {
    resetFields: vi.fn(),
    setFieldsValue: vi.fn(),
    validateFields: vi.fn(),
  };
  return {
    messageMock,
    apiMocks,
    modalConfirmMock,
    invalidateSkillCacheMock,
    parseErrorDetailMock,
    handleScanErrorMock,
    checkScanWarningsMock,
    showScanErrorModalMock,
    stableT,
    formMock,
  };
});

// ---------------------------------------------------------------------------
// Module mocks
// ---------------------------------------------------------------------------
vi.mock("@agentscope-ai/design", async () => {
  const React = await import("react");
  const passThrough = ({ children, ...props }: Record<string, unknown>) =>
    React.createElement("div", props, children as React.ReactNode);
  const Modal = Object.assign(passThrough, {
    confirm: hoisted.modalConfirmMock,
    info: vi.fn(),
    warning: vi.fn(),
    error: vi.fn(),
  });
  const Form = Object.assign(passThrough, {
    useForm: () => [hoisted.formMock],
  });
  return { __esModule: true, Modal, Form };
});

vi.mock("../../../api", () => ({
  __esModule: true,
  default: hoisted.apiMocks,
}));

vi.mock("../../../hooks/useAppMessage", () => ({
  useAppMessage: () => ({ message: hoisted.messageMock }),
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: hoisted.stableT,
    i18n: { language: "en" },
  }),
}));

vi.mock("../../../api/modules/skill", () => ({
  __esModule: true,
  invalidateSkillCache: hoisted.invalidateSkillCacheMock,
}));

vi.mock("../../../utils/error", () => ({
  __esModule: true,
  parseErrorDetail: hoisted.parseErrorDetailMock,
}));

vi.mock("../../../utils/scanError", () => ({
  __esModule: true,
  handleScanError: hoisted.handleScanErrorMock,
  checkScanWarnings: hoisted.checkScanWarningsMock,
  showScanErrorModal: hoisted.showScanErrorModalMock,
}));

vi.mock("../../../utils/agentDisplayName", () => ({
  getAgentDisplayName: (ws: { name?: string; id?: string }) => ws.name || ws.id,
}));

vi.mock("../../Agent/Skills/components", async () => {
  const React = await import("react");
  return {
    __esModule: true,
    parseFrontmatter: (content: string) => {
      const nameMatch = content.match(/name:\s*(.+)/);
      const descMatch = content.match(/description:\s*(.+)/);
      if (!nameMatch || !descMatch) return null;
      return { name: nameMatch[1].trim(), description: descMatch[1].trim() };
    },
    useConflictRenameModal: () => ({
      showConflictRenameModal: vi.fn().mockResolvedValue(null),
      conflictRenameModal: React.createElement("div", null, "conflict-modal"),
    }),
  };
});

vi.mock("../../../stores/uploadLimitStore", () => ({
  useUploadLimitStore: {
    getState: () => ({ uploadMaxSizeMb: null }),
  },
}));

vi.mock("../../../stores/agentStore", () => ({
  useAgentStore: () => ({
    selectedAgent: "agent-1",
    agents: [{ id: "agent-1" }],
  }),
}));

import { ApiError } from "../../../api/request";
import { useSkillPool } from "./useSkillPool";

const {
  apiMocks,
  invalidateSkillCacheMock,
  messageMock,
  parseErrorDetailMock,
} = hoisted;

function poolSkill(overrides: Record<string, unknown> = {}) {
  return {
    name: "test-skill",
    description: "A test skill",
    tags: [],
    source: "local" as const,
    ...overrides,
  };
}

describe("useSkillPool — install/upload refreshes list", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.listSkillPoolSkills.mockResolvedValue([]);
    apiMocks.listSkillWorkspaces.mockResolvedValue([]);
    apiMocks.getPoolBuiltinNotice.mockResolvedValue({
      has_updates: false,
      fingerprint: "",
      total_changes: 0,
    });
    apiMocks.getBlockedHistory.mockResolvedValue([]);
    apiMocks.getSkillScanner.mockResolvedValue({});
    parseErrorDetailMock.mockReturnValue(null);
    hoisted.handleScanErrorMock.mockReturnValue(false);
    hoisted.checkScanWarningsMock.mockResolvedValue(undefined);
  });

  it("handleZipImport: calls invalidateSkillCache + loadData after successful import", async () => {
    const importedNames = ["skill-a", "skill-b"];
    apiMocks.uploadSkillPoolZip.mockResolvedValue({
      count: 2,
      imported: importedNames,
    });
    // After import, loadData(true) is called which re-fetches pool skills
    apiMocks.listSkillPoolSkills
      .mockResolvedValueOnce([]) // initial load
      .mockResolvedValueOnce(importedNames.map((n) => poolSkill({ name: n })));

    const { result } = renderHook(() => useSkillPool());

    // Wait for initial load
    await waitFor(() => expect(result.current.loading).toBe(false));

    // Simulate zip file selection
    const file = new File(["PK"], "skills.zip", { type: "application/zip" });
    const fakeEvent = {
      target: { files: [file], value: "" },
    } as unknown as React.ChangeEvent<HTMLInputElement>;

    await act(async () => {
      await result.current.handleZipImport(fakeEvent);
    });

    // invalidateSkillCache should be called with pool: true
    expect(invalidateSkillCacheMock).toHaveBeenCalledWith({ pool: true });
    // Success message shown
    expect(messageMock.success).toHaveBeenCalled();
    // Data reloaded (listSkillPoolSkills called at least twice: initial + after import)
    expect(
      apiMocks.listSkillPoolSkills.mock.calls.length,
    ).toBeGreaterThanOrEqual(2);
  });

  it("handleConfirmImport: calls invalidateSkillCache + loadData after successful hub import", async () => {
    apiMocks.importPoolSkillFromHub.mockResolvedValue({ name: "hub-skill" });
    apiMocks.listSkillPoolSkills
      .mockResolvedValueOnce([]) // initial load
      .mockResolvedValueOnce([poolSkill({ name: "hub-skill" })]);

    const { result } = renderHook(() => useSkillPool());
    await waitFor(() => expect(result.current.loading).toBe(false));

    await act(async () => {
      await result.current.handleConfirmImport("https://example.com/skill.zip");
    });

    expect(invalidateSkillCacheMock).toHaveBeenCalledWith({ pool: true });
    expect(messageMock.success).toHaveBeenCalled();
    expect(
      apiMocks.listSkillPoolSkills.mock.calls.length,
    ).toBeGreaterThanOrEqual(2);
  });

  it("handleRefresh: calls invalidateSkillCache with pool+workspaces then reloads", async () => {
    apiMocks.refreshSkillPool.mockResolvedValue([
      poolSkill({ name: "refreshed" }),
    ]);
    apiMocks.listSkillPoolSkills.mockResolvedValueOnce([]);

    const { result } = renderHook(() => useSkillPool());
    await waitFor(() => expect(result.current.loading).toBe(false));

    await act(async () => {
      await result.current.handleRefresh();
    });

    expect(invalidateSkillCacheMock).toHaveBeenCalledWith({
      pool: true,
      workspaces: true,
    });
    expect(apiMocks.refreshSkillPool).toHaveBeenCalled();
  });

  it("handleDelete: on confirm, calls invalidateSkillCache + loadData", async () => {
    hoisted.modalConfirmMock.mockImplementation(
      (opts: { onOk: () => void }) => {
        opts.onOk();
      },
    );
    apiMocks.deleteSkillPoolSkill.mockResolvedValue(undefined);
    apiMocks.listSkillPoolSkills.mockResolvedValueOnce([]);

    const { result } = renderHook(() => useSkillPool());
    await waitFor(() => expect(result.current.loading).toBe(false));

    await act(async () => {
      await result.current.handleDelete(poolSkill({ name: "delete-me" }));
    });

    expect(hoisted.modalConfirmMock).toHaveBeenCalledWith(
      expect.objectContaining({ cancelText: "common.cancel" }),
    );
    expect(apiMocks.deleteSkillPoolSkill).toHaveBeenCalledWith("delete-me");
    expect(invalidateSkillCacheMock).toHaveBeenCalledWith({ pool: true });
    expect(messageMock.success).toHaveBeenCalled();
  });

  it("handleBatchDeletePool: calls invalidateSkillCache + loadData after batch delete", async () => {
    hoisted.modalConfirmMock.mockImplementation(
      (opts: { onOk: () => void }) => {
        opts.onOk();
      },
    );
    apiMocks.batchDeletePoolSkills.mockResolvedValue({
      results: { "skill-a": { success: true }, "skill-b": { success: true } },
    });
    apiMocks.listSkillPoolSkills.mockResolvedValueOnce([
      poolSkill({ name: "skill-a" }),
      poolSkill({ name: "skill-b" }),
    ]);

    const { result } = renderHook(() => useSkillPool());
    await waitFor(() => expect(result.current.loading).toBe(false));

    // Select some skills first
    act(() => {
      result.current.togglePoolSelect("skill-a");
      result.current.togglePoolSelect("skill-b");
    });

    await act(async () => {
      await result.current.handleBatchDeletePool();
    });

    expect(apiMocks.batchDeletePoolSkills).toHaveBeenCalledWith([
      "skill-a",
      "skill-b",
    ]);
    expect(invalidateSkillCacheMock).toHaveBeenCalledWith({ pool: true });
  });
});

// ---------------------------------------------------------------------------
// Helper: render and wait for initial load
// ---------------------------------------------------------------------------
async function renderAndLoad(overrides?: {
  skills?: Record<string, unknown>[];
  workspaces?: Record<string, unknown>[];
  notice?: Record<string, unknown>;
}) {
  apiMocks.listSkillPoolSkills.mockResolvedValue(
    (overrides?.skills || []).map((s) => poolSkill(s)),
  );
  apiMocks.listSkillWorkspaces.mockResolvedValue(overrides?.workspaces || []);
  apiMocks.getPoolBuiltinNotice.mockResolvedValue(
    overrides?.notice || {
      has_updates: false,
      fingerprint: "",
      total_changes: 0,
    },
  );
  const hook = renderHook(() => useSkillPool());
  await waitFor(() => expect(hook.result.current.loading).toBe(false));
  return hook;
}

// ---------------------------------------------------------------------------
// State management: togglePoolSelect, clearPoolSelection, toggleBatchMode, selectAllPool
// ---------------------------------------------------------------------------
describe("useSkillPool — state management", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.listSkillPoolSkills.mockResolvedValue([]);
    apiMocks.listSkillWorkspaces.mockResolvedValue([]);
    apiMocks.getPoolBuiltinNotice.mockResolvedValue({
      has_updates: false,
      fingerprint: "",
      total_changes: 0,
    });
    apiMocks.getBlockedHistory.mockResolvedValue([]);
    apiMocks.getSkillScanner.mockResolvedValue({});
    parseErrorDetailMock.mockReturnValue(null);
    hoisted.handleScanErrorMock.mockReturnValue(false);
    hoisted.checkScanWarningsMock.mockResolvedValue(undefined);
  });

  it("togglePoolSelect: adds and removes skills from selection", async () => {
    const { result } = await renderAndLoad({
      skills: [{ name: "a" }, { name: "b" }, { name: "c" }],
    });

    // Initially empty
    expect(result.current.selectedPoolSkills.size).toBe(0);

    // Add
    act(() => {
      result.current.togglePoolSelect("a");
    });
    expect(result.current.selectedPoolSkills.has("a")).toBe(true);

    // Add another
    act(() => {
      result.current.togglePoolSelect("b");
    });
    expect(result.current.selectedPoolSkills.size).toBe(2);

    // Remove
    act(() => {
      result.current.togglePoolSelect("a");
    });
    expect(result.current.selectedPoolSkills.has("a")).toBe(false);
    expect(result.current.selectedPoolSkills.has("b")).toBe(true);
  });

  it("clearPoolSelection: clears selection and disables batch mode", async () => {
    const { result } = await renderAndLoad({
      skills: [{ name: "x" }],
    });

    act(() => {
      result.current.togglePoolSelect("x");
      result.current.toggleBatchMode();
    });
    expect(result.current.selectedPoolSkills.size).toBe(1);
    expect(result.current.batchModeEnabled).toBe(true);

    act(() => {
      result.current.clearPoolSelection();
    });
    expect(result.current.selectedPoolSkills.size).toBe(0);
    expect(result.current.batchModeEnabled).toBe(false);
  });

  it("toggleBatchMode: enables and disables batch mode", async () => {
    const { result } = await renderAndLoad();

    expect(result.current.batchModeEnabled).toBe(false);
    act(() => {
      result.current.toggleBatchMode();
    });
    expect(result.current.batchModeEnabled).toBe(true);

    // Toggling again should clear selection and disable
    act(() => {
      result.current.togglePoolSelect("something");
    });
    act(() => {
      result.current.toggleBatchMode();
    });
    expect(result.current.batchModeEnabled).toBe(false);
    expect(result.current.selectedPoolSkills.size).toBe(0);
  });

  it("selectAllPool: selects all filtered skills", async () => {
    const { result } = await renderAndLoad({
      skills: [{ name: "alpha" }, { name: "beta" }],
    });

    act(() => {
      result.current.selectAllPool();
    });
    expect(result.current.selectedPoolSkills.size).toBe(2);
    expect(result.current.selectedPoolSkills.has("alpha")).toBe(true);
    expect(result.current.selectedPoolSkills.has("beta")).toBe(true);
  });

  it("setViewMode / setFilterOpen / setSearchQuery / setSearchTags: state setters work", async () => {
    const { result } = await renderAndLoad();

    expect(result.current.viewMode).toBe("card");
    act(() => {
      result.current.setViewMode("list");
    });
    expect(result.current.viewMode).toBe("list");

    expect(result.current.filterOpen).toBe(false);
    act(() => {
      result.current.setFilterOpen(true);
    });
    expect(result.current.filterOpen).toBe(true);

    act(() => {
      result.current.setSearchQuery("test");
    });
    expect(result.current.searchQuery).toBe("test");

    act(() => {
      result.current.setSearchTags(["tag:a"]);
    });
    expect(result.current.searchTags).toEqual(["tag:a"]);
  });
});

// ---------------------------------------------------------------------------
// loadData error path
// ---------------------------------------------------------------------------
describe("useSkillPool — loadData error", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.getBlockedHistory.mockResolvedValue([]);
    apiMocks.getSkillScanner.mockResolvedValue({});
    parseErrorDetailMock.mockReturnValue(null);
    hoisted.handleScanErrorMock.mockReturnValue(false);
    hoisted.checkScanWarningsMock.mockResolvedValue(undefined);
  });

  it("uses inline failure state without a stale load toast", async () => {
    apiMocks.listSkillPoolSkills.mockRejectedValue(new Error("Network error"));
    apiMocks.listSkillWorkspaces.mockResolvedValue([]);
    apiMocks.getPoolBuiltinNotice.mockResolvedValue({
      has_updates: false,
      fingerprint: "",
      total_changes: 0,
    });

    const { result } = renderHook(() => useSkillPool());
    await waitFor(() => expect(result.current.loading).toBe(false));

    expect(result.current.loadFailed).toBe(true);
    expect(messageMock.error).not.toHaveBeenCalled();
    expect(result.current.skills).toEqual([]);
  });

  it("uses inline failure state for non-Error rejections", async () => {
    apiMocks.listSkillPoolSkills.mockRejectedValue("string error");
    apiMocks.listSkillWorkspaces.mockResolvedValue([]);
    apiMocks.getPoolBuiltinNotice.mockResolvedValue({
      has_updates: false,
      fingerprint: "",
      total_changes: 0,
    });

    const { result } = renderHook(() => useSkillPool());
    await waitFor(() => expect(result.current.loading).toBe(false));

    expect(result.current.loadFailed).toBe(true);
    expect(messageMock.error).not.toHaveBeenCalled();
  });
});

// ---------------------------------------------------------------------------
// Modal / Drawer state: closeModal, openCreate, openBroadcast, closeDrawer
// ---------------------------------------------------------------------------
describe("useSkillPool — modal and drawer state", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.listSkillPoolSkills.mockResolvedValue([]);
    apiMocks.listSkillWorkspaces.mockResolvedValue([]);
    apiMocks.getPoolBuiltinNotice.mockResolvedValue({
      has_updates: false,
      fingerprint: "",
      total_changes: 0,
    });
    apiMocks.getBlockedHistory.mockResolvedValue([]);
    apiMocks.getSkillScanner.mockResolvedValue({});
    parseErrorDetailMock.mockReturnValue(null);
    hoisted.handleScanErrorMock.mockReturnValue(false);
    hoisted.checkScanWarningsMock.mockResolvedValue(undefined);
  });

  it("openCreate: sets mode to create and resets form", async () => {
    const { result } = await renderAndLoad();

    act(() => {
      result.current.openCreate();
    });
    expect(result.current.mode).toBe("create");
    expect(result.current.activeSkill).toBeNull();
    expect(result.current.detailLoading).toBe(false);
    expect(result.current.configText).toBe("{}");
    expect(hoisted.formMock.resetFields).toHaveBeenCalled();
    expect(hoisted.formMock.setFieldsValue).toHaveBeenCalledWith({
      name: "",
      content: "",
      tags: [],
    });
  });

  it("openBroadcast: sets mode to broadcast with skill name", async () => {
    const { result } = await renderAndLoad();

    act(() => {
      result.current.openBroadcast(poolSkill({ name: "my-skill" }));
    });
    expect(result.current.mode).toBe("broadcast");
    expect(result.current.broadcastInitialNames).toEqual(["my-skill"]);
  });

  it("openBroadcast: without skill sets empty initial names", async () => {
    const { result } = await renderAndLoad();

    act(() => {
      result.current.openBroadcast();
    });
    expect(result.current.mode).toBe("broadcast");
    expect(result.current.broadcastInitialNames).toEqual([]);
  });

  it("closeModal: resets all modal state", async () => {
    const { result } = await renderAndLoad();

    // Set some state first
    act(() => {
      result.current.openCreate();
    });
    expect(result.current.mode).toBe("create");

    act(() => {
      result.current.closeModal();
    });
    expect(result.current.mode).toBeNull();
    expect(result.current.activeSkill).toBeNull();
    expect(result.current.detailLoading).toBe(false);
    expect(result.current.configText).toBe("{}");
  });

  it("closeDrawer: resets drawer state", async () => {
    const { result } = await renderAndLoad();

    act(() => {
      result.current.openCreate();
    });
    act(() => {
      result.current.closeDrawer();
    });
    expect(result.current.mode).toBeNull();
    expect(result.current.activeSkill).toBeNull();
  });

  it("handleDrawerContentChange: updates drawer content and form", async () => {
    const { result } = await renderAndLoad();

    act(() => {
      result.current.openCreate();
    });
    act(() => {
      result.current.handleDrawerContentChange("new content");
    });
    expect(result.current.drawerContent).toBe("new content");
    expect(hoisted.formMock.setFieldsValue).toHaveBeenCalledWith({
      content: "new content",
    });
  });

  it("setConfigText / setShowMarkdown / setBuiltinAutoUpdateEnabled / setAutoSyncTargets: state setters", async () => {
    const { result } = await renderAndLoad();

    act(() => {
      result.current.setConfigText('{"key":"val"}');
    });
    expect(result.current.configText).toBe('{"key":"val"}');

    act(() => {
      result.current.setShowMarkdown(false);
    });
    expect(result.current.showMarkdown).toBe(false);

    act(() => {
      result.current.setBuiltinAutoUpdateEnabled(true);
    });
    expect(result.current.builtinAutoUpdateEnabled).toBe(true);

    act(() => {
      result.current.setAutoSyncEnabled(true);
    });
    expect(result.current.autoSyncEnabled).toBe(true);

    act(() => {
      result.current.setAutoSyncTargets(["agent-1"]);
    });
    expect(result.current.autoSyncTargets).toEqual(["agent-1"]);
  });

  it("setImportModalOpen: controls import modal visibility", async () => {
    const { result } = await renderAndLoad();

    expect(result.current.importModalOpen).toBe(false);
    act(() => {
      result.current.setImportModalOpen(true);
    });
    expect(result.current.importModalOpen).toBe(true);
  });
});

// ---------------------------------------------------------------------------
// openEdit
// ---------------------------------------------------------------------------
describe("useSkillPool — openEdit", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.listSkillPoolSkills.mockResolvedValue([]);
    apiMocks.listSkillWorkspaces.mockResolvedValue([]);
    apiMocks.getPoolBuiltinNotice.mockResolvedValue({
      has_updates: false,
      fingerprint: "",
      total_changes: 0,
    });
    apiMocks.getBlockedHistory.mockResolvedValue([]);
    apiMocks.getSkillScanner.mockResolvedValue({});
    parseErrorDetailMock.mockReturnValue(null);
    hoisted.handleScanErrorMock.mockReturnValue(false);
    hoisted.checkScanWarningsMock.mockResolvedValue(undefined);
  });

  it("loads detail and sets form values on success", async () => {
    const detail = {
      name: "my-skill",
      content: "name: my-skill\ndescription: test",
      config: { key: "value" },
      tags: ["tag1"],
      auto_update: true,
      auto_sync: true,
      auto_sync_targets: ["agent-1"],
    };
    apiMocks.getPoolSkill.mockResolvedValue(detail);

    const { result } = await renderAndLoad();

    await act(async () => {
      result.current.openEdit(poolSkill({ name: "my-skill" }));
    });

    expect(result.current.mode).toBe("edit");
    expect(result.current.activeSkill).toEqual(detail);
    expect(result.current.drawerContent).toBe(detail.content);
    expect(result.current.builtinAutoUpdateEnabled).toBe(true);
    expect(result.current.autoSyncEnabled).toBe(true);
    expect(result.current.autoSyncTargets).toEqual(["agent-1"]);
    expect(result.current.detailLoading).toBe(false);
    expect(hoisted.formMock.setFieldsValue).toHaveBeenCalledWith({
      name: "my-skill",
      content: detail.content,
      tags: ["tag1"],
    });
  });

  it("shows error and resets mode on failure", async () => {
    apiMocks.getPoolSkill.mockRejectedValue(new Error("Load failed"));

    const { result } = await renderAndLoad();

    await act(async () => {
      result.current.openEdit(poolSkill({ name: "bad-skill" }));
    });

    expect(messageMock.error).toHaveBeenCalledWith("Load failed");
    expect(result.current.mode).toBeNull();
    expect(result.current.detailLoading).toBe(false);
  });

  it("shows generic error when error is not Error instance", async () => {
    apiMocks.getPoolSkill.mockRejectedValue("some string");

    const { result } = await renderAndLoad();

    await act(async () => {
      result.current.openEdit(poolSkill({ name: "bad-skill" }));
    });

    expect(messageMock.error).toHaveBeenCalledWith("skills.loadFailed");
  });

  it("handles detail with no config gracefully", async () => {
    apiMocks.getPoolSkill.mockResolvedValue({
      name: "no-config",
      content: "content",
      tags: [],
    });

    const { result } = await renderAndLoad();

    await act(async () => {
      result.current.openEdit(poolSkill({ name: "no-config" }));
    });

    expect(result.current.configText).toBe("{}");
    expect(result.current.builtinAutoUpdateEnabled).toBe(false);
    expect(result.current.autoSyncEnabled).toBe(false);
    expect(result.current.autoSyncTargets).toEqual([]);
  });
});

// ---------------------------------------------------------------------------
// validateFrontmatter
// ---------------------------------------------------------------------------
describe("useSkillPool — validateFrontmatter", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.listSkillPoolSkills.mockResolvedValue([]);
    apiMocks.listSkillWorkspaces.mockResolvedValue([]);
    apiMocks.getPoolBuiltinNotice.mockResolvedValue({
      has_updates: false,
      fingerprint: "",
      total_changes: 0,
    });
    apiMocks.getBlockedHistory.mockResolvedValue([]);
    apiMocks.getSkillScanner.mockResolvedValue({});
    parseErrorDetailMock.mockReturnValue(null);
    hoisted.handleScanErrorMock.mockReturnValue(false);
    hoisted.checkScanWarningsMock.mockResolvedValue(undefined);
  });

  it("rejects when content is empty", async () => {
    const { result } = await renderAndLoad();

    await expect(result.current.validateFrontmatter(null, "")).rejects.toThrow(
      "skills.pleaseInputContent",
    );
  });

  it("rejects when no frontmatter found", async () => {
    const { result } = await renderAndLoad();

    await expect(
      result.current.validateFrontmatter(null, "just plain text"),
    ).rejects.toThrow("skills.frontmatterRequired");
  });

  it("rejects when frontmatter has no name", async () => {
    const { result } = await renderAndLoad();

    // parseFrontmatter mock returns {name, description} only if both match
    // Content with description but no name
    await expect(
      result.current.validateFrontmatter(null, "description: some desc"),
    ).rejects.toThrow("skills.frontmatterRequired");
  });

  it("resolves when frontmatter has name and description", async () => {
    const { result } = await renderAndLoad();

    await expect(
      result.current.validateFrontmatter(
        null,
        "name: my-skill\ndescription: A test skill",
      ),
    ).resolves.toBeUndefined();
  });

  it("uses drawerContent when value is empty and resolves with valid frontmatter", async () => {
    const { result } = await renderAndLoad();

    // Set drawer content with valid frontmatter
    act(() => {
      result.current.handleDrawerContentChange("name: test\ndescription: desc");
    });

    // Pass empty value — should use drawerContent which has valid frontmatter
    await expect(
      result.current.validateFrontmatter(null, ""),
    ).resolves.toBeUndefined();
  });
});

// ---------------------------------------------------------------------------
// openImportBuiltin
// ---------------------------------------------------------------------------
describe("useSkillPool — openImportBuiltin", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.listSkillPoolSkills.mockResolvedValue([]);
    apiMocks.listSkillWorkspaces.mockResolvedValue([]);
    apiMocks.getPoolBuiltinNotice.mockResolvedValue({
      has_updates: false,
      fingerprint: "",
      total_changes: 0,
    });
    apiMocks.getBlockedHistory.mockResolvedValue([]);
    apiMocks.getSkillScanner.mockResolvedValue({});
    parseErrorDetailMock.mockReturnValue(null);
    hoisted.handleScanErrorMock.mockReturnValue(false);
    hoisted.checkScanWarningsMock.mockResolvedValue(undefined);
  });

  it("loads sources and opens modal on success", async () => {
    const sources = [{ name: "builtin-a" }];
    apiMocks.listPoolBuiltinSources.mockResolvedValue(sources);
    apiMocks.getPoolBuiltinNotice.mockResolvedValue({
      has_updates: false,
      fingerprint: "",
      total_changes: 0,
    });

    const { result } = await renderAndLoad();

    expect(result.current.importBuiltinModalOpen).toBe(false);

    await act(async () => {
      result.current.openImportBuiltin();
    });

    expect(result.current.importBuiltinModalOpen).toBe(true);
    expect(result.current.builtinSources).toEqual(sources);
    expect(result.current.importBuiltinLoading).toBe(false);
  });

  it("marks builtin notice as seen when has_updates and fingerprint", async () => {
    const { result } = await renderAndLoad();

    // Override mock AFTER initial load to return the update notice
    apiMocks.listPoolBuiltinSources.mockResolvedValue([]);
    apiMocks.getPoolBuiltinNotice.mockResolvedValue({
      has_updates: true,
      fingerprint: "fp-123",
      total_changes: 3,
    });

    await act(async () => {
      result.current.openImportBuiltin();
    });

    expect(result.current.importBuiltinModalOpen).toBe(true);
    expect(result.current.builtinNotice).toEqual({
      has_updates: true,
      fingerprint: "fp-123",
      total_changes: 3,
    });
  });

  it("shows error when loading sources fails", async () => {
    apiMocks.listPoolBuiltinSources.mockRejectedValue(
      new Error("Fetch failed"),
    );
    apiMocks.getPoolBuiltinNotice.mockResolvedValue({
      has_updates: false,
      fingerprint: "",
      total_changes: 0,
    });

    const { result } = await renderAndLoad();

    await act(async () => {
      result.current.openImportBuiltin();
    });

    expect(messageMock.error).toHaveBeenCalledWith("Fetch failed");
    expect(result.current.importBuiltinModalOpen).toBe(false);
    expect(result.current.importBuiltinLoading).toBe(false);
  });

  it("closeImportBuiltin: does nothing when loading", async () => {
    apiMocks.listPoolBuiltinSources.mockImplementation(
      () => new Promise(() => {}), // never resolves
    );

    const { result } = await renderAndLoad();

    // Start import (will be stuck loading)
    act(() => {
      result.current.openImportBuiltin();
    });

    // Try to close while loading — should be no-op
    act(() => {
      result.current.closeImportBuiltin();
    });
    // Modal should still be in whatever state (loading blocks close)
  });

  it("closeImportBuiltin: closes modal when not loading", async () => {
    apiMocks.listPoolBuiltinSources.mockResolvedValue([]);

    const { result } = await renderAndLoad();

    await act(async () => {
      result.current.openImportBuiltin();
    });
    expect(result.current.importBuiltinModalOpen).toBe(true);

    act(() => {
      result.current.closeImportBuiltin();
    });
    expect(result.current.importBuiltinModalOpen).toBe(false);
  });

  it("closeImportModal: does nothing when importing", async () => {
    apiMocks.importPoolSkillFromHub.mockImplementation(
      () => new Promise(() => {}), // never resolves
    );

    const { result } = await renderAndLoad();

    act(() => {
      result.current.setImportModalOpen(true);
    });
    // Start import (stuck)
    act(() => {
      result.current.handleConfirmImport("http://example.com/skill.zip");
    });

    // Try close while importing
    act(() => {
      result.current.closeImportModal();
    });
    // Modal stays open because importing is true
  });

  it("closeImportModal: closes modal when not importing", async () => {
    const { result } = await renderAndLoad();

    act(() => {
      result.current.setImportModalOpen(true);
    });
    expect(result.current.importModalOpen).toBe(true);

    act(() => {
      result.current.closeImportModal();
    });
    expect(result.current.importModalOpen).toBe(false);
  });
});

// ---------------------------------------------------------------------------
// getBuiltinImportStatusLabel
// ---------------------------------------------------------------------------
describe("useSkillPool — getBuiltinImportStatusLabel", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.listSkillPoolSkills.mockResolvedValue([]);
    apiMocks.listSkillWorkspaces.mockResolvedValue([]);
    apiMocks.getPoolBuiltinNotice.mockResolvedValue({
      has_updates: false,
      fingerprint: "",
      total_changes: 0,
    });
    apiMocks.getBlockedHistory.mockResolvedValue([]);
    apiMocks.getSkillScanner.mockResolvedValue({});
    parseErrorDetailMock.mockReturnValue(null);
    hoisted.handleScanErrorMock.mockReturnValue(false);
    hoisted.checkScanWarningsMock.mockResolvedValue(undefined);
  });

  // getBuiltinImportStatusLabel is not directly exposed, but we can test
  // indirectly through handleImportBuiltins conflict flow. For now, we
  // verify it exists as part of the hook return.
  it("hook returns expected shape including all functions", async () => {
    const { result } = await renderAndLoad();

    // Verify key returned properties exist
    expect(typeof result.current.handleRefresh).toBe("function");
    expect(typeof result.current.openCreate).toBe("function");
    expect(typeof result.current.openEdit).toBe("function");
    expect(typeof result.current.openBroadcast).toBe("function");
    expect(typeof result.current.handleBroadcast).toBe("function");
    expect(typeof result.current.handleImportBuiltins).toBe("function");
    expect(typeof result.current.handleBuiltinLanguageSwitch).toBe("function");
    expect(typeof result.current.handleAutomationQuickAction).toBe("function");
    expect(typeof result.current.handleSavePoolSkill).toBe("function");
    expect(typeof result.current.handleDelete).toBe("function");
    expect(typeof result.current.handleZipImport).toBe("function");
    expect(typeof result.current.handleConfirmImport).toBe("function");
    expect(typeof result.current.handleBatchDeletePool).toBe("function");
    expect(typeof result.current.togglePoolSelect).toBe("function");
    expect(typeof result.current.toggleBatchMode).toBe("function");
    expect(typeof result.current.selectAllPool).toBe("function");
    expect(typeof result.current.clearPoolSelection).toBe("function");
    expect(typeof result.current.validateFrontmatter).toBe("function");
    expect(typeof result.current.closeModal).toBe("function");
    expect(typeof result.current.closeDrawer).toBe("function");
    expect(typeof result.current.openImportBuiltin).toBe("function");
    expect(typeof result.current.closeImportBuiltin).toBe("function");
    expect(typeof result.current.closeImportModal).toBe("function");
    expect(typeof result.current.handleDrawerContentChange).toBe("function");
  });
});

// ---------------------------------------------------------------------------
// Independent automation actions from the card menu.
// ---------------------------------------------------------------------------
describe("useSkillPool — handleAutomationQuickAction", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.listSkillPoolSkills.mockResolvedValue([]);
    apiMocks.listSkillWorkspaces.mockResolvedValue([]);
    apiMocks.getPoolBuiltinNotice.mockResolvedValue({
      has_updates: false,
      fingerprint: "",
      total_changes: 0,
    });
    apiMocks.getBlockedHistory.mockResolvedValue([]);
    apiMocks.getSkillScanner.mockResolvedValue({});
    parseErrorDetailMock.mockReturnValue(null);
    hoisted.handleScanErrorMock.mockReturnValue(false);
    hoisted.checkScanWarningsMock.mockResolvedValue(undefined);
  });

  it.each([
    ["auto_sync", false],
    ["auto_sync", true],
    ["auto_update", false],
    ["auto_update", true],
  ] as const)("toggles only %s from %s", async (setting, enabled) => {
    apiMocks.updatePoolSkillAutomation.mockResolvedValue({});

    const { result } = await renderAndLoad();

    await act(async () => {
      await result.current.handleAutomationQuickAction(
        poolSkill({
          name: "auto-skill",
          source: "builtin",
          auto_sync: enabled,
          auto_update: enabled,
        }),
        setting,
      );
    });

    expect(apiMocks.updatePoolSkillAutomation).toHaveBeenCalledWith(
      "auto-skill",
      setting === "auto_update"
        ? { auto_update: !enabled }
        : { auto_sync: { enabled: !enabled } },
    );
    expect(messageMock.success).toHaveBeenCalledWith(
      `${
        setting === "auto_update"
          ? "skillPool.builtinAutoUpdate"
          : "skillPool.autoSync"
      }: ${enabled ? "common.disabled" : "common.enabled"}`,
    );
    expect(invalidateSkillCacheMock).toHaveBeenCalledWith({
      pool: true,
      workspaces: true,
    });
  });

  it("toggles auto_sync only for non-builtin skill", async () => {
    apiMocks.updatePoolSkillAutomation.mockResolvedValue({});

    const { result } = await renderAndLoad();

    await act(async () => {
      await result.current.handleAutomationQuickAction(
        poolSkill({ name: "custom-skill", source: "local", auto_sync: false }),
        "auto_sync",
      );
    });

    expect(apiMocks.updatePoolSkillAutomation).toHaveBeenCalledWith(
      "custom-skill",
      { auto_sync: { enabled: true } },
    );
    expect(messageMock.success).toHaveBeenCalledWith(
      "skillPool.autoSync: common.enabled",
    );
  });

  it("warns when automation response has attention items", async () => {
    apiMocks.updatePoolSkillAutomation.mockResolvedValue({
      automation: { pool_failed: ["auto-skill"], sync_failed: [] },
    });

    const { result } = await renderAndLoad();

    await act(async () => {
      await result.current.handleAutomationQuickAction(
        poolSkill({
          name: "auto-skill",
          source: "builtin",
          auto_sync: false,
          auto_update: false,
        }),
        "auto_update",
      );
    });

    expect(messageMock.warning).toHaveBeenCalledWith(
      "skillPool.automationNeedsAttention",
    );
    expect(messageMock.success).not.toHaveBeenCalled();
  });

  it.each(["auto_sync", "auto_update"] as const)(
    "toggles %s directly for a builtin skill with mixed state",
    async (setting) => {
      apiMocks.updatePoolSkillAutomation.mockResolvedValue({});

      const { result } = await renderAndLoad();

      await act(async () => {
        await result.current.handleAutomationQuickAction(
          poolSkill({
            name: "mixed-skill",
            source: "builtin",
            auto_sync: true,
            auto_update: false,
          }),
          setting,
        );
      });

      expect(apiMocks.updatePoolSkillAutomation).toHaveBeenCalledWith(
        "mixed-skill",
        setting === "auto_update"
          ? { auto_update: true }
          : { auto_sync: { enabled: false } },
      );
      expect(apiMocks.getPoolSkill).not.toHaveBeenCalled();
      expect(result.current.mode).toBeNull();
    },
  );

  it("clears the pending state after a failed update", async () => {
    let rejectUpdate!: (reason: Error) => void;
    apiMocks.updatePoolSkillAutomation.mockReturnValue(
      new Promise((_resolve, reject) => {
        rejectUpdate = reject;
      }),
    );
    const { result } = await renderAndLoad();
    let pending!: Promise<void>;

    act(() => {
      pending = result.current.handleAutomationQuickAction(
        poolSkill({ name: "pending-skill" }),
        "auto_sync",
      );
    });

    expect(result.current.automationPendingSkills.has("pending-skill")).toBe(
      true,
    );

    await act(async () => {
      rejectUpdate(new Error("Update failed"));
      await pending;
    });

    expect(result.current.automationPendingSkills.size).toBe(0);
    expect(messageMock.error).toHaveBeenCalledWith("Update failed");
  });

  it("shows error when API fails", async () => {
    apiMocks.updatePoolSkillAutomation.mockRejectedValue(
      new Error("Update failed"),
    );

    const { result } = await renderAndLoad();

    await act(async () => {
      await result.current.handleAutomationQuickAction(
        poolSkill({
          name: "fail-skill",
          source: "builtin",
          auto_sync: false,
          auto_update: false,
        }),
        "auto_sync",
      );
    });

    expect(messageMock.error).toHaveBeenCalledWith("Update failed");
  });

  it("shows generic error when error is not Error instance", async () => {
    apiMocks.updatePoolSkillAutomation.mockRejectedValue("string error");

    const { result } = await renderAndLoad();

    await act(async () => {
      await result.current.handleAutomationQuickAction(
        poolSkill({
          name: "fail-skill",
          source: "builtin",
          auto_sync: false,
          auto_update: false,
        }),
        "auto_sync",
      );
    });

    expect(messageMock.error).toHaveBeenCalledWith(
      "skillPool.automationFailed",
    );
  });
});

// ---------------------------------------------------------------------------
// handleBuiltinLanguageSwitch
// ---------------------------------------------------------------------------
describe("useSkillPool — handleBuiltinLanguageSwitch", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.listSkillPoolSkills.mockResolvedValue([]);
    apiMocks.listSkillWorkspaces.mockResolvedValue([]);
    apiMocks.getPoolBuiltinNotice.mockResolvedValue({
      has_updates: false,
      fingerprint: "",
      total_changes: 0,
    });
    apiMocks.getBlockedHistory.mockResolvedValue([]);
    apiMocks.getSkillScanner.mockResolvedValue({});
    parseErrorDetailMock.mockReturnValue(null);
    hoisted.handleScanErrorMock.mockReturnValue(false);
    hoisted.checkScanWarningsMock.mockResolvedValue(undefined);
  });

  it("returns early if language is the same", async () => {
    const { result } = await renderAndLoad();

    const skill = {
      name: "builtin-skill",
      source: "builtin",
      content: "",
      config: {},
      tags: [],
      builtin_language: "en",
    } as Parameters<
      ReturnType<typeof useSkillPool>["handleBuiltinLanguageSwitch"]
    >[0];

    await act(async () => {
      await result.current.handleBuiltinLanguageSwitch(skill, "en");
    });

    expect(apiMocks.updatePoolBuiltin).not.toHaveBeenCalled();
  });

  it("updates language when confirmed", async () => {
    hoisted.modalConfirmMock.mockImplementation(
      (opts: { onOk: () => void }) => {
        opts.onOk();
      },
    );
    apiMocks.updatePoolBuiltin.mockResolvedValue(undefined);

    const { result } = await renderAndLoad();

    const skill = {
      name: "builtin-skill",
      source: "builtin",
      content: "",
      config: {},
      tags: [],
      builtin_language: "en",
    } as Parameters<
      ReturnType<typeof useSkillPool>["handleBuiltinLanguageSwitch"]
    >[0];

    await act(async () => {
      await result.current.handleBuiltinLanguageSwitch(skill, "zh");
    });

    expect(apiMocks.updatePoolBuiltin).toHaveBeenCalledWith(
      "builtin-skill",
      "zh",
    );
    expect(messageMock.success).toHaveBeenCalled();
    expect(invalidateSkillCacheMock).toHaveBeenCalledWith({
      pool: true,
      workspaces: true,
    });
  });

  it("does nothing when user cancels confirmation", async () => {
    hoisted.modalConfirmMock.mockImplementation(
      (opts: { onCancel: () => void }) => {
        opts.onCancel();
      },
    );

    const { result } = await renderAndLoad();

    const skill = {
      name: "builtin-skill",
      source: "builtin",
      content: "",
      config: {},
      tags: [],
      builtin_language: "en",
    } as Parameters<
      ReturnType<typeof useSkillPool>["handleBuiltinLanguageSwitch"]
    >[0];

    await act(async () => {
      await result.current.handleBuiltinLanguageSwitch(skill, "zh");
    });

    expect(apiMocks.updatePoolBuiltin).not.toHaveBeenCalled();
  });

  it("shows error when update fails", async () => {
    hoisted.modalConfirmMock.mockImplementation(
      (opts: { onOk: () => void }) => {
        opts.onOk();
      },
    );
    apiMocks.updatePoolBuiltin.mockRejectedValue(new Error("Update failed"));

    const { result } = await renderAndLoad();

    const skill = {
      name: "builtin-skill",
      source: "builtin",
      content: "",
      config: {},
      tags: [],
      builtin_language: "en",
    } as Parameters<
      ReturnType<typeof useSkillPool>["handleBuiltinLanguageSwitch"]
    >[0];

    await act(async () => {
      await result.current.handleBuiltinLanguageSwitch(skill, "zh");
    });

    expect(messageMock.error).toHaveBeenCalledWith("Update failed");
  });
});

// ---------------------------------------------------------------------------
// handleImportBuiltins
// ---------------------------------------------------------------------------
describe("useSkillPool — handleImportBuiltins", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.listSkillPoolSkills.mockResolvedValue([]);
    apiMocks.listSkillWorkspaces.mockResolvedValue([]);
    apiMocks.getPoolBuiltinNotice.mockResolvedValue({
      has_updates: false,
      fingerprint: "",
      total_changes: 0,
    });
    apiMocks.getBlockedHistory.mockResolvedValue([]);
    apiMocks.getSkillScanner.mockResolvedValue({});
    parseErrorDetailMock.mockReturnValue(null);
    hoisted.handleScanErrorMock.mockReturnValue(false);
    hoisted.checkScanWarningsMock.mockResolvedValue(undefined);
  });

  it("returns early for empty selections", async () => {
    const { result } = await renderAndLoad();

    await act(async () => {
      await result.current.handleImportBuiltins([]);
    });

    expect(apiMocks.importSelectedPoolBuiltins).not.toHaveBeenCalled();
  });

  it("shows success and reloads on successful import", async () => {
    apiMocks.importSelectedPoolBuiltins.mockResolvedValue({
      imported: ["skill-a"],
      updated: ["skill-b"],
      unchanged: [],
    });

    const { result } = await renderAndLoad();

    await act(async () => {
      await result.current.handleImportBuiltins([
        { skill_name: "skill-a", language: "en" },
        { skill_name: "skill-b", language: "zh" },
      ]);
    });

    expect(messageMock.success).toHaveBeenCalled();
    expect(invalidateSkillCacheMock).toHaveBeenCalledWith({
      pool: true,
      workspaces: true,
    });
  });

  it("shows info when only unchanged results", async () => {
    apiMocks.importSelectedPoolBuiltins.mockResolvedValue({
      imported: [],
      updated: [],
      unchanged: ["skill-a"],
    });

    const { result } = await renderAndLoad();

    await act(async () => {
      await result.current.handleImportBuiltins([
        { skill_name: "skill-a", language: "en" },
      ]);
    });

    expect(messageMock.info).toHaveBeenCalled();
  });

  it("shows conflict modal on error with conflicts", async () => {
    const conflictError = {
      response: {
        data: {
          conflicts: [{ skill_name: "s1", language: "en", status: "outdated" }],
        },
      },
    };
    apiMocks.importSelectedPoolBuiltins.mockRejectedValue(conflictError);
    parseErrorDetailMock.mockReturnValue({
      conflicts: [
        {
          skill_name: "s1",
          language: "en",
          status: "outdated",
          current_version_text: "1.0",
          source_version_text: "2.0",
        },
      ],
    });

    const { result } = await renderAndLoad();

    await act(async () => {
      await result.current.handleImportBuiltins([
        { skill_name: "s1", language: "en" },
      ]);
    });

    expect(hoisted.modalConfirmMock).toHaveBeenCalled();
  });

  it("shows error on generic failure", async () => {
    apiMocks.importSelectedPoolBuiltins.mockRejectedValue(
      new Error("Import failed"),
    );
    parseErrorDetailMock.mockReturnValue(null);

    const { result } = await renderAndLoad();

    await act(async () => {
      await result.current.handleImportBuiltins([
        { skill_name: "s1", language: "en" },
      ]);
    });

    expect(messageMock.error).toHaveBeenCalledWith("Import failed");
  });
});

// ---------------------------------------------------------------------------
// handleBroadcast
// ---------------------------------------------------------------------------
const completedDownloadJob = (skillName = "skill-a") => ({
  job_id: `job-${skillName}`,
  state: "completed",
  error: null,
});

// The real download is a job now: start returns the job, the console polls it
// only while it is still running.
const wireCompletedDownloads = () => {
  apiMocks.startSkillPoolDownload.mockImplementation(
    (payload: { skill_name: string }) =>
      completedDownloadJob(payload.skill_name),
  );
  apiMocks.getSkillPoolDownload.mockImplementation(() =>
    completedDownloadJob(),
  );
};

describe("useSkillPool — handleBroadcast", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    wireCompletedDownloads();
    // vi.clearAllMocks() keeps implementations, so give the preview a clean
    // default: a rejection mocked by a neighbouring test would otherwise leak
    // in and silently skip the job these tests assert on.
    apiMocks.downloadSkillPoolSkill.mockResolvedValue(undefined);
    apiMocks.listSkillPoolSkills.mockResolvedValue([]);
    apiMocks.listSkillWorkspaces.mockResolvedValue([]);
    apiMocks.getPoolBuiltinNotice.mockResolvedValue({
      has_updates: false,
      fingerprint: "",
      total_changes: 0,
    });
    apiMocks.getBlockedHistory.mockResolvedValue([]);
    apiMocks.getSkillScanner.mockResolvedValue({});
    parseErrorDetailMock.mockReturnValue(null);
    hoisted.handleScanErrorMock.mockReturnValue(false);
    hoisted.checkScanWarningsMock.mockResolvedValue(undefined);
  });

  // The job router test pins these receipts to the serialized API response.
  it.each([rollbackJobs.io, rollbackJobs.cancel])(
    "excludes the unresolved pair after a $state job and remount",
    async (receipt) => {
      const name = "round-" + receipt.job_id;
      const options = {
        skills: [{ name }],
        workspaces: ["x", "y"].map((agent_id) => ({
          agent_id,
          skill_names: [],
        })),
      };
      const { result, unmount } = await renderAndLoad(options);
      apiMocks.startSkillPoolDownload.mockResolvedValueOnce({
        job_id: receipt.job_id,
        state: "running",
      });
      apiMocks.getSkillPoolDownload.mockResolvedValueOnce(receipt);
      await act(async () => result.current.handleBroadcast([name], ["x", "y"]));
      act(() => result.current.openBatchBroadcast());
      expect(result.current.retryIds).toEqual(["y"]);
      expect(messageMock.warning).toHaveBeenCalledWith(
        expect.stringContaining(name + " → x"),
      );
      unmount();
      const next = await renderAndLoad(options);
      await act(async () =>
        next.result.current.handleBroadcast([name], ["x", "y"]),
      );
      expect(apiMocks.startSkillPoolDownload).toHaveBeenCalledTimes(2);
      expect(apiMocks.startSkillPoolDownload).toHaveBeenLastCalledWith({
        skill_name: name,
        targets: [{ workspace_id: "y" }],
      });
    },
  );

  it("preserves scan findings alongside an incomplete rollback", async () => {
    const { result } = await renderAndLoad();
    const scan = {
      type: "security_scan_failed",
      skill_name: "blocked",
      max_severity: "high",
      findings: [{ title: "blocked", file_path: "SKILL.md" }],
      restore_failures: [{ workspace_id: "x", step: "manifest" }],
    };
    apiMocks.startSkillPoolDownload.mockResolvedValueOnce({
      job_id: "scan",
      state: "failed",
      result: scan,
    });
    await act(async () =>
      result.current.handleBroadcast(["blocked"], ["x", "y"]),
    );
    expect(result.current.retryIds).toEqual(["y"]);
    expect(messageMock.warning).toHaveBeenCalledWith(
      expect.stringContaining("blocked → x"),
    );
    expect(hoisted.showScanErrorModalMock).toHaveBeenCalledWith(
      scan,
      hoisted.stableT,
    );
  });

  it("only retries restored targets after a failed rollback", async () => {
    const name = "needs-reconciliation";
    const options = {
      skills: [{ name }, { name: "other" }],
      workspaces: ["x", "y"].map((agent_id) => ({ agent_id, skill_names: [] })),
    };
    const { result, unmount } = await renderAndLoad(options);
    act(() => result.current.togglePoolSelect(name));
    act(() => result.current.openBatchBroadcast());
    apiMocks.startSkillPoolDownload.mockResolvedValueOnce({
      job_id: "rollback",
      state: "running",
    });
    apiMocks.getSkillPoolDownload.mockResolvedValueOnce({
      job_id: "rollback",
      state: "failed",
      error: "raw rollback detail",
      result: {
        restore_failures: [
          { workspace_id: "x", step: "files" },
          { workspace_id: "x", step: "manifest" },
        ],
      },
    });
    await act(async () => result.current.handleBroadcast([name], ["x", "y"]));
    expect(apiMocks.startSkillPoolDownload).toHaveBeenCalledTimes(1);
    act(() => result.current.openBatchBroadcast());
    expect(result.current.retryIds).toEqual(["y"]);
    expect(messageMock.warning).toHaveBeenCalledWith(
      expect.stringContaining("skillPool.unconfirmedDelivery " + name + " → x"),
    );
    expect(messageMock.error).not.toHaveBeenCalledWith("raw rollback detail");
    await act(async () =>
      result.current.handleBroadcast(
        result.current.broadcastInitialNames,
        result.current.retryIds!,
      ),
    );
    expect(apiMocks.startSkillPoolDownload).toHaveBeenLastCalledWith({
      skill_name: name,
      targets: [{ workspace_id: "y" }],
    });
    unmount();
    const next = await renderAndLoad(options);
    await act(async () => next.result.current.handleBroadcast([name], ["x"]));
    expect(apiMocks.startSkillPoolDownload).toHaveBeenCalledTimes(2);
    await act(async () =>
      next.result.current.handleBroadcast(["other"], ["x"]),
    );
    expect(apiMocks.startSkillPoolDownload).toHaveBeenCalledTimes(3);
    expect(apiMocks.startSkillPoolDownload).toHaveBeenLastCalledWith({
      skill_name: "other",
      targets: [{ workspace_id: "x" }],
    });
  });

  it.each(["files", "manifest"])(
    "holds the submitted group when %s rollback has no matching target",
    async (step) => {
      const name = "unmapped-" + step;
      const { result } = await renderAndLoad();
      apiMocks.startSkillPoolDownload.mockResolvedValueOnce({
        job_id: "unmapped",
        state: "failed",
        result: { restore_failures: [{ workspace_id: "other", step }] },
      });
      await act(async () => result.current.handleBroadcast([name], ["x", "y"]));
      expect(result.current.retryIds).toEqual([]);
      expect(messageMock.warning).toHaveBeenCalledWith(
        expect.stringContaining(name + " → x, y"),
      );
      await act(async () =>
        result.current.handleBroadcast([name], ["x", "y", "other"]),
      );
      expect(apiMocks.startSkillPoolDownload).toHaveBeenCalledTimes(2);
      expect(apiMocks.startSkillPoolDownload).toHaveBeenLastCalledWith({
        skill_name: name,
        targets: [{ workspace_id: "other" }],
      });
    },
  );

  it("releases the whole rejected group when a workspace disappears before job creation", async () => {
    const name = "removed-target";
    const x = { agent_id: "x", skill_names: [] };
    const { result, unmount } = await renderAndLoad({
      skills: [{ name }],
      workspaces: [x, { agent_id: "y", skill_names: [] }],
    });
    apiMocks.startSkillPoolDownload.mockRejectedValueOnce(
      new ApiError(404, "Workspace 'y' not found"),
    );
    await act(async () => result.current.handleBroadcast([name], ["x", "y"]));
    expect(apiMocks.startSkillPoolDownload).toHaveBeenCalledTimes(1);
    expect(apiMocks.startSkillPoolDownload).toHaveBeenCalledWith({
      skill_name: name,
      targets: [{ workspace_id: "x" }, { workspace_id: "y" }],
    });
    expect(apiMocks.getSkillPoolDownload).not.toHaveBeenCalled();
    unmount();

    const next = await renderAndLoad({ skills: [{ name }], workspaces: [x] });
    await act(async () => next.result.current.handleBroadcast([name], ["x"]));
    expect(apiMocks.startSkillPoolDownload).toHaveBeenCalledTimes(2);
    expect(apiMocks.startSkillPoolDownload).toHaveBeenLastCalledWith({
      skill_name: name,
      targets: [{ workspace_id: "x" }],
    });
    expect(messageMock.warning).not.toHaveBeenCalledWith(
      "skillPool.unconfirmedDelivery",
    );
    expect(messageMock.error).toHaveBeenCalled();
  });

  it.each([
    ["timeout", new ApiError(408, "timeout")],
    ["server error", new ApiError(503, "offline")],
    ["unreadable response", new ApiError(404, "not found", true)],
  ] as const)(
    "keeps delivery locked after a start with %s",
    async (reason, error) => {
      const name = "uncertain-" + reason;
      const { result, unmount } = await renderAndLoad();
      apiMocks.startSkillPoolDownload.mockRejectedValueOnce(error);
      await act(async () => result.current.handleBroadcast([name], ["x"]));
      unmount();
      const next = await renderAndLoad();
      await act(async () => next.result.current.handleBroadcast([name], ["x"]));
      expect(apiMocks.startSkillPoolDownload).toHaveBeenCalledTimes(1);
      expect(messageMock.warning).toHaveBeenCalledWith(
        "skillPool.unconfirmedDelivery",
      );
    },
  );

  it("keeps delivery locked if a created job disappears while polling", async () => {
    const name = "lost-status";
    const { result, unmount } = await renderAndLoad();
    apiMocks.startSkillPoolDownload.mockResolvedValueOnce({
      job_id: "accepted",
      state: "running",
    });
    apiMocks.getSkillPoolDownload.mockRejectedValueOnce(
      new ApiError(404, "Job not found"),
    );
    await act(async () => result.current.handleBroadcast([name], ["x"]));
    expect(apiMocks.getSkillPoolDownload).toHaveBeenCalledTimes(1);
    unmount();
    const next = await renderAndLoad();
    await act(async () => next.result.current.handleBroadcast([name], ["x"]));
    expect(apiMocks.startSkillPoolDownload).toHaveBeenCalledTimes(1);
    expect(messageMock.warning).toHaveBeenCalledWith(
      "skillPool.unconfirmedDelivery",
    );
  });

  it.each([false, true])(
    "blocks lost job receipts even after catalog reload and re-entry (overwrite %s)",
    async (overwrite) => {
      const name = overwrite ? "unknown-overwrite" : "unknown-create";
      const options = {
        skills: [{ name }],
        workspaces: [{ agent_id: "x", skill_names: overwrite ? [name] : [] }],
      };
      const { result, unmount } = await renderAndLoad(options);
      if (overwrite) {
        parseErrorDetailMock.mockReturnValue({
          conflicts: [{ skill_name: name, workspace_id: "x" }],
        });
        apiMocks.downloadSkillPoolSkill.mockRejectedValueOnce(
          new Error("conflict"),
        );
      }
      apiMocks.startSkillPoolDownload.mockRejectedValueOnce(
        new Error("receipt lost"),
      );
      let run!: Promise<void>;
      await act(async () => {
        run = result.current.handleBroadcast([name], ["x"]);
      });
      if (overwrite)
        await act(async () => {
          result.current.review!.resolve(new Set());
          await run;
        });
      else await run;
      await act(async () => result.current.retryLoad());
      await act(async () => result.current.handleBroadcast([name], ["x"]));
      unmount();
      const next = await renderAndLoad(options);
      act(() => next.result.current.openBroadcast());
      await act(async () => next.result.current.handleBroadcast([name], ["x"]));
      expect(apiMocks.startSkillPoolDownload).toHaveBeenCalledTimes(1);
      expect(apiMocks.downloadSkillPoolSkill).toHaveBeenCalledTimes(1);
    },
  );

  it("reopens only the edited, unskipped and unfinished pairs", async () => {
    const { result } = await renderAndLoad({
      skills: ["a", "b", "c", "d"].map((name) => ({ name })),
      workspaces: ["x", "y"].map((agent_id) => ({ agent_id, skill_names: [] })),
    });
    act(() => {
      result.current.togglePoolSelect("a");
      result.current.togglePoolSelect("b");
    });
    act(() => result.current.openBatchBroadcast());
    expect(result.current.broadcastInitialNames).toEqual(["a", "b"]);
    parseErrorDetailMock.mockReturnValue({
      conflicts: [{ skill_name: "c", workspace_id: "x" }],
    });
    apiMocks.downloadSkillPoolSkill
      .mockResolvedValueOnce({})
      .mockRejectedValueOnce(new Error("conflict"));
    apiMocks.startSkillPoolDownload
      .mockResolvedValueOnce(completedDownloadJob("a"))
      .mockResolvedValueOnce({ job_id: "stopped", state: "failed" });
    let run!: Promise<void>;
    await act(async () => {
      run = result.current.handleBroadcast(["a", "c", "d"], ["x", "y"]);
    });
    await act(async () => {
      result.current.review!.resolve(new Set([JSON.stringify(["c", "x"])]));
      await run;
    });
    expect(result.current.selectedPoolSkills.has("b")).toBe(true);
    act(() => result.current.openBatchBroadcast());
    expect(result.current.broadcastInitialNames).toEqual(["c", "d"]);
    await act(async () =>
      result.current.handleBroadcast(
        result.current.broadcastInitialNames,
        result.current.retryIds!,
      ),
    );
    expect(
      apiMocks.startSkillPoolDownload.mock.calls.slice(2).map(([p]) => p),
    ).toEqual([
      { skill_name: "c", targets: [{ workspace_id: "y" }] },
      {
        skill_name: "d",
        targets: [{ workspace_id: "x" }, { workspace_id: "y" }],
      },
    ]);
    expect([...result.current.selectedPoolSkills]).toEqual(["b"]);
  });

  it("retries the failed overwrite without repeating the completed installation", async () => {
    const { result } = await renderAndLoad({
      skills: [{ name: "a" }],
      workspaces: [
        { agent_id: "x", skill_names: [] },
        { agent_id: "y", skill_names: ["a"] },
      ],
    });
    act(() => result.current.togglePoolSelect("a"));
    parseErrorDetailMock.mockReturnValue({
      conflicts: [{ skill_name: "a", workspace_id: "y" }],
    });
    apiMocks.downloadSkillPoolSkill.mockRejectedValueOnce(
      new Error("conflict"),
    );
    apiMocks.startSkillPoolDownload
      .mockResolvedValueOnce(completedDownloadJob("a"))
      .mockResolvedValueOnce({ job_id: "stop", state: "cancelled" });
    let run!: Promise<void>;
    await act(async () => {
      run = result.current.handleBroadcast(["a"], ["x", "y"]);
    });
    await act(async () => {
      result.current.review!.resolve(new Set());
      await run;
    });
    expect([...result.current.selectedPoolSkills]).toEqual(["a"]);
    await act(async () => result.current.handleBroadcast(["a"], ["x", "y"]));
    expect(apiMocks.downloadSkillPoolSkill).toHaveBeenLastCalledWith({
      skill_name: "a",
      targets: [{ workspace_id: "y" }],
      preview_only: true,
    });
    expect(apiMocks.startSkillPoolDownload).toHaveBeenCalledTimes(3);
    expect(apiMocks.startSkillPoolDownload).toHaveBeenLastCalledWith({
      skill_name: "a",
      targets: [{ workspace_id: "y" }],
    });
  });

  it("removes only skipped pairs from the confirmed plan", async () => {
    const { result } = await renderAndLoad();
    parseErrorDetailMock.mockReturnValue({
      conflicts: [{ skill_name: "a", workspace_id: "y" }],
    });
    apiMocks.downloadSkillPoolSkill.mockRejectedValueOnce(
      new Error("conflict"),
    );
    let run!: Promise<void>;
    await act(async () => {
      run = result.current.handleBroadcast(["a", "b"], ["x", "y"]);
    });
    await act(async () => {
      result.current.review!.resolve(new Set([JSON.stringify(["a", "y"])]));
      await run;
    });
    expect(apiMocks.startSkillPoolDownload.mock.calls.map(([p]) => p)).toEqual([
      { skill_name: "a", targets: [{ workspace_id: "x" }] },
      {
        skill_name: "b",
        targets: [{ workspace_id: "x" }, { workspace_id: "y" }],
      },
    ]);
  });

  it("broadcasts successfully without conflicts", async () => {
    apiMocks.downloadSkillPoolSkill.mockResolvedValue(undefined);

    const { result } = await renderAndLoad();

    await act(async () => {
      await result.current.handleBroadcast(["skill-a"], ["ws-1", "ws-2"]);
    });

    // The preview stays on the blocking endpoint; the real download is a job
    // the console can follow and cancel.
    expect(apiMocks.downloadSkillPoolSkill).toHaveBeenCalled();
    expect(apiMocks.startSkillPoolDownload).toHaveBeenCalledWith({
      skill_name: "skill-a",
      targets: [{ workspace_id: "ws-1" }, { workspace_id: "ws-2" }],
    });
    expect(messageMock.error).not.toHaveBeenCalled();
    expect(messageMock.success).toHaveBeenCalled();
    expect(invalidateSkillCacheMock).toHaveBeenCalledWith({
      pool: true,
      workspaces: true,
    });
  });

  it("handles broadcast with conflicts and user confirms", async () => {
    // First call (preview) throws with conflicts
    apiMocks.downloadSkillPoolSkill.mockRejectedValueOnce({
      conflicts: true,
    });

    parseErrorDetailMock.mockReturnValue({
      conflicts: [
        {
          skill_name: "skill-a",
          workspace_id: "ws-1",
          workspace_name: "Workspace 1",
          reason: "conflict",
        },
      ],
    });

    const { result } = await renderAndLoad();

    let running!: Promise<void>;
    await act(async () => {
      running = result.current.handleBroadcast(["skill-a"], ["ws-1"]);
    });
    expect(result.current.review?.conflicts).toHaveLength(1);
    expect(apiMocks.startSkillPoolDownload).not.toHaveBeenCalled();
    await act(async () => {
      result.current.review!.resolve(new Set<string>());
      await running;
    });

    expect(apiMocks.startSkillPoolDownload).toHaveBeenCalledWith(
      expect.objectContaining({ overwrite: true }),
    );
    expect(messageMock.success).toHaveBeenCalled();
  });

  it("cancels broadcast when user rejects conflict confirmation", async () => {
    apiMocks.downloadSkillPoolSkill.mockRejectedValueOnce({ conflicts: true });
    parseErrorDetailMock.mockReturnValue({
      conflicts: [
        {
          skill_name: "skill-a",
          workspace_id: "ws-1",
          workspace_name: "Workspace 1",
          reason: "conflict",
        },
      ],
    });

    const { result } = await renderAndLoad();

    let running!: Promise<void>;
    await act(async () => {
      running = result.current.handleBroadcast(["skill-a"], ["ws-1"]);
    });
    expect(result.current.review?.conflicts).toHaveLength(1);
    expect(apiMocks.startSkillPoolDownload).not.toHaveBeenCalled();
    await act(async () => {
      result.current.review!.resolve(null);
      await running;
    });

    // Should not have called download again for actual broadcast
    expect(apiMocks.downloadSkillPoolSkill).toHaveBeenCalledTimes(1);
    expect(apiMocks.startSkillPoolDownload).not.toHaveBeenCalled();
    expect(messageMock.success).not.toHaveBeenCalled();
  });

  it("handles builtin_upgrade conflicts", async () => {
    apiMocks.downloadSkillPoolSkill.mockRejectedValueOnce({
      conflicts: true,
    });

    parseErrorDetailMock.mockReturnValue({
      conflicts: [
        {
          skill_name: "skill-a",
          workspace_id: "ws-1",
          workspace_name: "WS1",
          reason: "builtin_upgrade",
          current_version_text: "1.0",
          source_version_text: "2.0",
        },
      ],
    });

    const { result } = await renderAndLoad();

    let running!: Promise<void>;
    await act(async () => {
      running = result.current.handleBroadcast(["skill-a"], ["ws-1"]);
    });
    expect(result.current.review?.conflicts).toHaveLength(1);
    expect(apiMocks.startSkillPoolDownload).not.toHaveBeenCalled();
    await act(async () => {
      result.current.review!.resolve(new Set<string>());
      await running;
    });

    expect(messageMock.success).toHaveBeenCalled();
  });

  it("handles language_switch conflicts", async () => {
    apiMocks.downloadSkillPoolSkill.mockRejectedValueOnce({
      conflicts: true,
    });

    parseErrorDetailMock.mockReturnValue({
      conflicts: [
        {
          skill_name: "skill-a",
          workspace_id: "ws-1",
          workspace_name: "WS1",
          reason: "language_switch",
          source_language: "zh",
          current_language: "en",
        },
      ],
    });

    const { result } = await renderAndLoad();

    let running!: Promise<void>;
    await act(async () => {
      running = result.current.handleBroadcast(["skill-a"], ["ws-1"]);
    });
    expect(result.current.review?.conflicts).toHaveLength(1);
    expect(apiMocks.startSkillPoolDownload).not.toHaveBeenCalled();
    await act(async () => {
      result.current.review!.resolve(new Set<string>());
      await running;
    });

    expect(messageMock.success).toHaveBeenCalled();
  });

  it("shows error when broadcast fails without conflicts", async () => {
    apiMocks.downloadSkillPoolSkill.mockRejectedValue(
      new Error("Broadcast error"),
    );
    parseErrorDetailMock.mockReturnValue(null);

    const { result } = await renderAndLoad();

    await act(async () => {
      await result.current.handleBroadcast(["skill-a"], ["ws-1"]);
    });

    expect(messageMock.error).toHaveBeenCalledWith("Broadcast error");
  });

  it("shows generic error when broadcast fails with non-Error", async () => {
    apiMocks.downloadSkillPoolSkill.mockRejectedValue("string error");
    parseErrorDetailMock.mockReturnValue(null);

    const { result } = await renderAndLoad();

    await act(async () => {
      await result.current.handleBroadcast(["skill-a"], ["ws-1"]);
    });

    expect(messageMock.error).toHaveBeenCalledWith("skillPool.broadcastFailed");
  });

  it("returns early when handleScanError returns true", async () => {
    apiMocks.downloadSkillPoolSkill.mockRejectedValue("scan-error");
    hoisted.handleScanErrorMock.mockReturnValueOnce(true);

    const { result } = await renderAndLoad();

    await act(async () => {
      await result.current.handleBroadcast(["skill-a"], ["ws-1"]);
    });

    expect(messageMock.error).not.toHaveBeenCalled();
  });

  it("stops the job when the user cancels the download", async () => {
    apiMocks.startSkillPoolDownload.mockResolvedValue({
      job_id: "job-skill-a",
      state: "running",
      error: null,
    });
    apiMocks.cancelSkillPoolDownload.mockResolvedValue({
      job_id: "job-skill-a",
      state: "cancelling",
      error: null,
    });
    apiMocks.getSkillPoolDownload.mockResolvedValue({
      job_id: "job-skill-a",
      state: "cancelled",
      error: null,
    });

    const { result } = await renderAndLoad();

    let broadcast: Promise<void> | undefined;
    await act(async () => {
      broadcast = result.current.handleBroadcast(["skill-a"], ["ws-1"]);
    });
    // React flushes state only when the act scope exits, so assert the running
    // state out here -- inside act it would always read null.
    await waitFor(() => expect(result.current.downloadState).toBe("running"));
    result.current.cancelDownload();
    await act(async () => {
      await broadcast;
    });

    expect(apiMocks.cancelSkillPoolDownload).toHaveBeenCalledWith(
      "job-skill-a",
    );
    expect(messageMock.warning).toHaveBeenCalledWith("skills.importCancelled");
    expect(messageMock.success).not.toHaveBeenCalled();
    expect(invalidateSkillCacheMock).toHaveBeenCalledWith({
      pool: true,
      workspaces: true,
    });
    expect(result.current.downloadState).toBeNull();
  });

  it("stops the batch when cancel lands after a job finished", async () => {
    let finishFirst: (job: unknown) => void = () => {};
    apiMocks.startSkillPoolDownload
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            finishFirst = resolve;
          }),
      )
      .mockImplementation((payload: { skill_name: string }) =>
        completedDownloadJob(payload.skill_name),
      );

    const { result } = await renderAndLoad();

    let broadcast: Promise<void> = Promise.resolve();
    act(() => {
      broadcast = result.current.handleBroadcast(
        ["skill-a", "skill-b"],
        ["ws-1"],
      );
    });
    await waitFor(() =>
      expect(apiMocks.startSkillPoolDownload).toHaveBeenCalledTimes(1),
    );

    // Finish skill-a, then cancel in the same tick: there is no live handle
    // for skill-b yet, so only the batch flag can stop it.
    finishFirst(completedDownloadJob("skill-a"));
    result.current.cancelDownload();

    await act(async () => {
      await broadcast;
    });

    expect(apiMocks.startSkillPoolDownload).toHaveBeenCalledTimes(1);
    expect(messageMock.warning).toHaveBeenCalledWith("skills.importCancelled");
    expect(messageMock.success).not.toHaveBeenCalled();
  });

  it("keeps a finished final job successful when cancel lands too late", async () => {
    let finish: (job: unknown) => void = () => {};
    apiMocks.startSkillPoolDownload.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );

    const { result } = await renderAndLoad();

    let broadcast: Promise<void> = Promise.resolve();
    act(() => {
      broadcast = result.current.handleBroadcast(["skill-a"], ["ws-1"]);
    });
    await waitFor(() =>
      expect(apiMocks.startSkillPoolDownload).toHaveBeenCalledTimes(1),
    );

    // The only job finishes and the user cancels in the same tick: every
    // target the batch promised is installed, so this is a success, not a
    // cancellation. Checking the flag after the last job would report the
    // opposite and skip the success warnings.
    finish(completedDownloadJob("skill-a"));
    result.current.cancelDownload();

    await act(async () => {
      await broadcast;
    });

    expect(messageMock.success).toHaveBeenCalled();
    expect(messageMock.warning).not.toHaveBeenCalled();
  });

  it("shows the scanner findings when a job is rejected by the scan", async () => {
    apiMocks.startSkillPoolDownload.mockResolvedValue({
      job_id: "job-skill-a",
      state: "failed",
      error: "security scan failed",
      result: {
        type: "security_scan_failed",
        skill_name: "skill-a",
        max_severity: "high",
        findings: [{ title: "blocked", file_path: "SKILL.md" }],
      },
    });

    const { result } = await renderAndLoad();

    await act(async () => {
      await result.current.handleBroadcast(["skill-a"], ["ws-1"]);
    });

    expect(hoisted.showScanErrorModalMock).toHaveBeenCalledWith(
      expect.objectContaining({ type: "security_scan_failed" }),
      hoisted.stableT,
    );
    expect(messageMock.error).not.toHaveBeenCalledWith("security scan failed");
  });

  it("shows the job error when a download job fails", async () => {
    apiMocks.startSkillPoolDownload.mockResolvedValue({
      job_id: "job-skill-a",
      state: "failed",
      error: "Disk full",
    });

    const { result } = await renderAndLoad();

    await act(async () => {
      await result.current.handleBroadcast(["skill-a"], ["ws-1"]);
    });

    expect(messageMock.error).toHaveBeenCalledWith("Disk full");
    expect(messageMock.success).not.toHaveBeenCalled();
    expect(result.current.downloadState).toBeNull();
  });
});

// ---------------------------------------------------------------------------
// handleSavePoolSkill
// ---------------------------------------------------------------------------
describe("useSkillPool — handleSavePoolSkill", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.listSkillPoolSkills.mockResolvedValue([]);
    apiMocks.listSkillWorkspaces.mockResolvedValue([]);
    apiMocks.getPoolBuiltinNotice.mockResolvedValue({
      has_updates: false,
      fingerprint: "",
      total_changes: 0,
    });
    apiMocks.getBlockedHistory.mockResolvedValue([]);
    apiMocks.getSkillScanner.mockResolvedValue({});
    parseErrorDetailMock.mockReturnValue(null);
    hoisted.handleScanErrorMock.mockReturnValue(false);
    hoisted.checkScanWarningsMock.mockResolvedValue(undefined);
  });

  it("returns early when form validation fails", async () => {
    hoisted.formMock.validateFields.mockRejectedValue(new Error("validation"));

    const { result } = await renderAndLoad();
    act(() => {
      result.current.openCreate();
    });

    await act(async () => {
      await result.current.handleSavePoolSkill();
    });

    expect(apiMocks.createSkillPoolSkill).not.toHaveBeenCalled();
    expect(apiMocks.saveSkillPoolSkill).not.toHaveBeenCalled();
  });

  it("returns early when skill name is empty", async () => {
    hoisted.formMock.validateFields.mockResolvedValue({
      name: "",
      content: "some content",
      tags: [],
    });

    const { result } = await renderAndLoad();
    act(() => {
      result.current.openCreate();
    });

    await act(async () => {
      await result.current.handleSavePoolSkill();
    });

    expect(apiMocks.createSkillPoolSkill).not.toHaveBeenCalled();
  });

  it("returns early when content is empty", async () => {
    hoisted.formMock.validateFields.mockResolvedValue({
      name: "test",
      content: "",
      tags: [],
    });

    const { result } = await renderAndLoad();
    act(() => {
      result.current.openCreate();
    });

    await act(async () => {
      await result.current.handleSavePoolSkill();
    });

    expect(apiMocks.createSkillPoolSkill).not.toHaveBeenCalled();
  });

  it("shows error for invalid JSON config", async () => {
    hoisted.formMock.validateFields.mockResolvedValue({
      name: "test",
      content: "some content",
      tags: [],
    });

    const { result } = await renderAndLoad();
    act(() => {
      result.current.openCreate();
    });
    act(() => {
      result.current.setConfigText("{invalid json");
    });

    await act(async () => {
      await result.current.handleSavePoolSkill();
    });

    expect(messageMock.error).toHaveBeenCalledWith("skills.configInvalidJson");
  });

  it("creates new skill successfully", async () => {
    hoisted.formMock.validateFields.mockResolvedValue({
      name: "new-skill",
      content: "name: new-skill\ndescription: test",
      tags: ["tag1"],
    });
    apiMocks.createSkillPoolSkill.mockResolvedValue({ name: "new-skill" });
    apiMocks.updatePoolSkillTags.mockResolvedValue(undefined);

    const { result } = await renderAndLoad();
    act(() => {
      result.current.openCreate();
    });

    await act(async () => {
      await result.current.handleSavePoolSkill();
    });

    expect(apiMocks.createSkillPoolSkill).toHaveBeenCalledWith({
      name: "new-skill",
      content: "name: new-skill\ndescription: test",
      config: {},
    });
    expect(apiMocks.updatePoolSkillTags).toHaveBeenCalledWith("new-skill", [
      "tag1",
    ]);
    expect(messageMock.success).toHaveBeenCalled();
  });

  it("edits existing skill successfully", async () => {
    const detail = {
      name: "existing",
      content: "content",
      config: {},
      tags: ["old-tag"],
      auto_update: false,
      auto_update_targets: [],
    };
    apiMocks.getPoolSkill.mockResolvedValue(detail);

    hoisted.formMock.validateFields.mockResolvedValue({
      name: "existing",
      content: "updated content",
      tags: ["new-tag"],
    });
    apiMocks.saveSkillPoolSkill.mockResolvedValue({
      success: true,
      mode: "edit",
      name: "existing",
    });
    apiMocks.updatePoolSkillTags.mockResolvedValue(undefined);

    const { result } = await renderAndLoad();

    await act(async () => {
      result.current.openEdit(poolSkill({ name: "existing" }));
    });

    await act(async () => {
      await result.current.handleSavePoolSkill();
    });

    expect(apiMocks.saveSkillPoolSkill).toHaveBeenCalled();
    expect(apiMocks.updatePoolSkillTags).toHaveBeenCalledWith("existing", [
      "new-tag",
    ]);
  });

  it("handles conflict error with overwrite confirmation in edit mode", async () => {
    const detail = {
      name: "existing",
      content: "content",
      config: {},
      tags: [],
      auto_update: false,
      auto_update_targets: [],
    };
    apiMocks.getPoolSkill.mockResolvedValue(detail);

    hoisted.formMock.validateFields.mockResolvedValue({
      name: "existing",
      content: "updated",
      tags: [],
    });

    // First save fails with conflict
    apiMocks.saveSkillPoolSkill
      .mockRejectedValueOnce(new Error("conflict"))
      .mockResolvedValueOnce({ success: true, mode: "edit", name: "existing" });

    parseErrorDetailMock
      .mockReturnValueOnce({ reason: "conflict" })
      .mockReturnValue(null);

    hoisted.modalConfirmMock.mockImplementation(
      (opts: { onOk: () => void }) => {
        opts.onOk();
      },
    );

    const { result } = await renderAndLoad();

    await act(async () => {
      result.current.openEdit(poolSkill({ name: "existing" }));
    });

    await act(async () => {
      await result.current.handleSavePoolSkill();
    });

    // Should have tried to save twice (initial + overwrite)
    expect(apiMocks.saveSkillPoolSkill).toHaveBeenCalledTimes(2);
  });

  it("handles noop result by closing drawer", async () => {
    hoisted.formMock.validateFields.mockResolvedValue({
      name: "noop-skill",
      content: "content",
      tags: [],
    });
    apiMocks.createSkillPoolSkill.mockResolvedValue({ name: "noop-skill" });
    // Make it return noop mode - need to adjust the .then mapping
    // Actually the create path maps to {success:true, mode:"edit", name:...}
    // So noop only happens from save path. Let's test edit mode noop.
    const detail = {
      name: "noop-skill",
      content: "content",
      config: {},
      tags: [],
      auto_update: false,
      auto_update_targets: [],
    };
    apiMocks.getPoolSkill.mockResolvedValue(detail);
    apiMocks.saveSkillPoolSkill.mockResolvedValue({
      success: true,
      mode: "noop",
      name: "noop-skill",
    });

    const { result } = await renderAndLoad();

    await act(async () => {
      result.current.openEdit(poolSkill({ name: "noop-skill" }));
    });

    await act(async () => {
      await result.current.handleSavePoolSkill();
    });

    // Should close drawer without success message for noop
    expect(result.current.mode).toBeNull();
  });
});

// ---------------------------------------------------------------------------
// handleZipImport edge cases
// ---------------------------------------------------------------------------
describe("useSkillPool — handleZipImport edge cases", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.listSkillPoolSkills.mockResolvedValue([]);
    apiMocks.listSkillWorkspaces.mockResolvedValue([]);
    apiMocks.getPoolBuiltinNotice.mockResolvedValue({
      has_updates: false,
      fingerprint: "",
      total_changes: 0,
    });
    apiMocks.getBlockedHistory.mockResolvedValue([]);
    apiMocks.getSkillScanner.mockResolvedValue({});
    parseErrorDetailMock.mockReturnValue(null);
    hoisted.handleScanErrorMock.mockReturnValue(false);
    hoisted.checkScanWarningsMock.mockResolvedValue(undefined);
  });

  it("does nothing when no file selected", async () => {
    const { result } = await renderAndLoad();

    const fakeEvent = {
      target: { files: [], value: "" },
    } as unknown as React.ChangeEvent<HTMLInputElement>;

    await act(async () => {
      await result.current.handleZipImport(fakeEvent);
    });

    expect(apiMocks.uploadSkillPoolZip).not.toHaveBeenCalled();
  });

  it("shows warning for non-zip file", async () => {
    const { result } = await renderAndLoad();

    const file = new File(["data"], "skills.txt", { type: "text/plain" });
    const fakeEvent = {
      target: { files: [file], value: "" },
    } as unknown as React.ChangeEvent<HTMLInputElement>;

    await act(async () => {
      await result.current.handleZipImport(fakeEvent);
    });

    expect(messageMock.warning).toHaveBeenCalledWith("skills.zipOnly");
    expect(apiMocks.uploadSkillPoolZip).not.toHaveBeenCalled();
  });

  it("shows info when no new imports (count=0)", async () => {
    apiMocks.uploadSkillPoolZip.mockResolvedValue({ count: 0, imported: [] });

    const { result } = await renderAndLoad();

    const file = new File(["PK"], "skills.zip", { type: "application/zip" });
    const fakeEvent = {
      target: { files: [file], value: "" },
    } as unknown as React.ChangeEvent<HTMLInputElement>;

    await act(async () => {
      await result.current.handleZipImport(fakeEvent);
    });

    expect(messageMock.info).toHaveBeenCalledWith("skillPool.noNewImports");
  });

  it("shows error on upload failure without conflicts", async () => {
    apiMocks.uploadSkillPoolZip.mockRejectedValue(new Error("Upload failed"));
    parseErrorDetailMock.mockReturnValue(null);

    const { result } = await renderAndLoad();

    const file = new File(["PK"], "skills.zip", { type: "application/zip" });
    const fakeEvent = {
      target: { files: [file], value: "" },
    } as unknown as React.ChangeEvent<HTMLInputElement>;

    await act(async () => {
      await result.current.handleZipImport(fakeEvent);
    });

    expect(messageMock.error).toHaveBeenCalledWith("Upload failed");
  });

  it("breaks on scan error during upload", async () => {
    apiMocks.uploadSkillPoolZip.mockRejectedValue("scan-error");
    hoisted.handleScanErrorMock.mockReturnValueOnce(true);

    const { result } = await renderAndLoad();

    const file = new File(["PK"], "skills.zip", { type: "application/zip" });
    const fakeEvent = {
      target: { files: [file], value: "" },
    } as unknown as React.ChangeEvent<HTMLInputElement>;

    await act(async () => {
      await result.current.handleZipImport(fakeEvent);
    });

    expect(messageMock.error).not.toHaveBeenCalled();
  });
});

// ---------------------------------------------------------------------------
// handleConfirmImport edge cases
// ---------------------------------------------------------------------------
describe("useSkillPool — handleConfirmImport edge cases", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.listSkillPoolSkills.mockResolvedValue([]);
    apiMocks.listSkillWorkspaces.mockResolvedValue([]);
    apiMocks.getPoolBuiltinNotice.mockResolvedValue({
      has_updates: false,
      fingerprint: "",
      total_changes: 0,
    });
    apiMocks.getBlockedHistory.mockResolvedValue([]);
    apiMocks.getSkillScanner.mockResolvedValue({});
    parseErrorDetailMock.mockReturnValue(null);
    hoisted.handleScanErrorMock.mockReturnValue(false);
    hoisted.checkScanWarningsMock.mockResolvedValue(undefined);
  });

  it("shows error on import failure", async () => {
    apiMocks.importPoolSkillFromHub.mockRejectedValue(
      new Error("Import failed"),
    );
    parseErrorDetailMock.mockReturnValue(null);

    const { result } = await renderAndLoad();

    await act(async () => {
      await result.current.handleConfirmImport("https://example.com/skill.zip");
    });

    expect(messageMock.error).toHaveBeenCalledWith("Import failed");
    expect(result.current.importing).toBe(false);
  });

  it("shows generic error when import fails with non-Error", async () => {
    apiMocks.importPoolSkillFromHub.mockRejectedValue("string error");
    parseErrorDetailMock.mockReturnValue(null);

    const { result } = await renderAndLoad();

    await act(async () => {
      await result.current.handleConfirmImport("https://example.com/skill.zip");
    });

    expect(messageMock.error).toHaveBeenCalledWith("skills.uploadFailed");
  });

  it("returns early when handleScanError returns true", async () => {
    apiMocks.importPoolSkillFromHub.mockRejectedValue("scan-error");
    hoisted.handleScanErrorMock.mockReturnValueOnce(true);

    const { result } = await renderAndLoad();

    await act(async () => {
      await result.current.handleConfirmImport("https://example.com/skill.zip");
    });

    expect(messageMock.error).not.toHaveBeenCalled();
  });
});

// ---------------------------------------------------------------------------
// handleBatchDeletePool edge cases
// ---------------------------------------------------------------------------
describe("useSkillPool — handleBatchDeletePool edge cases", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.listSkillPoolSkills.mockResolvedValue([]);
    apiMocks.listSkillWorkspaces.mockResolvedValue([]);
    apiMocks.getPoolBuiltinNotice.mockResolvedValue({
      has_updates: false,
      fingerprint: "",
      total_changes: 0,
    });
    apiMocks.getBlockedHistory.mockResolvedValue([]);
    apiMocks.getSkillScanner.mockResolvedValue({});
    parseErrorDetailMock.mockReturnValue(null);
    hoisted.handleScanErrorMock.mockReturnValue(false);
    hoisted.checkScanWarningsMock.mockResolvedValue(undefined);
  });

  it("returns early when no skills selected", async () => {
    const { result } = await renderAndLoad({
      skills: [{ name: "skill-a" }, { name: "skill-b" }],
    });

    await act(async () => {
      await result.current.handleBatchDeletePool();
    });

    expect(apiMocks.batchDeletePoolSkills).not.toHaveBeenCalled();
  });

  it("does not delete when user cancels confirmation", async () => {
    hoisted.modalConfirmMock.mockImplementation(
      (opts: { onCancel: () => void }) => {
        opts.onCancel();
      },
    );

    const { result } = await renderAndLoad({
      skills: [{ name: "skill-a" }, { name: "skill-b" }],
    });

    act(() => {
      result.current.togglePoolSelect("skill-a");
    });

    await act(async () => {
      await result.current.handleBatchDeletePool();
    });

    expect(apiMocks.batchDeletePoolSkills).not.toHaveBeenCalled();
  });

  it("reconciles lost responses after a failed first read and removes renamed targets", async () => {
    const { result } = await renderAndLoad({
      skills: [{ name: "a" }, { name: "b" }],
    });
    act(() => {
      result.current.togglePoolSelect("a");
      result.current.togglePoolSelect("b");
    });
    hoisted.modalConfirmMock.mockImplementation((opts: { onOk: () => void }) =>
      opts.onOk(),
    );
    apiMocks.batchDeletePoolSkills.mockRejectedValueOnce(new Error("lost"));
    apiMocks.listSkillPoolSkills.mockRejectedValueOnce(new Error("offline"));
    await act(async () => result.current.handleBatchDeletePool());
    expect(result.current.loadFailed).toBe(true);
    expect(result.current.selectedPoolSkills.size).toBe(2);
    await act(async () => result.current.handleBatchDeletePool());
    expect(apiMocks.batchDeletePoolSkills).toHaveBeenCalledTimes(1);
    apiMocks.listSkillPoolSkills.mockResolvedValueOnce([
      poolSkill({ name: "b" }),
    ]);
    await act(async () => result.current.retryLoad());
    expect([...result.current.selectedPoolSkills]).toEqual(["b"]);
    apiMocks.listSkillPoolSkills.mockResolvedValueOnce([
      poolSkill({ name: "renamed" }),
    ]);
    await act(async () => result.current.retryLoad());
    act(() => result.current.openBatchBroadcast());
    expect(result.current.selectedPoolSkills.size).toBe(0);
    expect(result.current.broadcastInitialNames).toEqual([]);
  });
  it("shows warning on partial failure", async () => {
    hoisted.modalConfirmMock.mockImplementation(
      (opts: { onOk: () => void }) => {
        opts.onOk();
      },
    );
    apiMocks.batchDeletePoolSkills.mockResolvedValue({
      results: {
        "skill-a": { success: true },
        "skill-b": { success: false },
      },
    });

    const { result } = await renderAndLoad({
      skills: [{ name: "skill-a" }, { name: "skill-b" }],
    });

    act(() => {
      result.current.togglePoolSelect("skill-a");
      result.current.togglePoolSelect("skill-b");
    });

    await act(async () => {
      await result.current.handleBatchDeletePool();
    });

    expect(messageMock.warning).toHaveBeenCalled();
    expect([...result.current.selectedPoolSkills]).toEqual(["skill-b"]);
    await act(async () => {
      await result.current.handleBatchDeletePool();
    });
    expect(apiMocks.batchDeletePoolSkills).toHaveBeenLastCalledWith([
      "skill-b",
    ]);
  });

  it("shows error when batch delete API fails", async () => {
    hoisted.modalConfirmMock.mockImplementation(
      (opts: { onOk: () => void }) => {
        opts.onOk();
      },
    );
    apiMocks.batchDeletePoolSkills.mockRejectedValue(new Error("Batch failed"));

    const { result } = await renderAndLoad({
      skills: [{ name: "skill-a" }, { name: "skill-b" }],
    });

    act(() => {
      result.current.togglePoolSelect("skill-a");
    });

    await act(async () => {
      await result.current.handleBatchDeletePool();
    });

    expect(messageMock.error).toHaveBeenCalledWith("Batch failed");
  });

  it("shows generic error when batch delete fails with non-Error", async () => {
    hoisted.modalConfirmMock.mockImplementation(
      (opts: { onOk: () => void }) => {
        opts.onOk();
      },
    );
    apiMocks.batchDeletePoolSkills.mockRejectedValue("string error");

    const { result } = await renderAndLoad({
      skills: [{ name: "skill-a" }, { name: "skill-b" }],
    });

    act(() => {
      result.current.togglePoolSelect("skill-a");
    });

    await act(async () => {
      await result.current.handleBatchDeletePool();
    });

    expect(messageMock.error).toHaveBeenCalledWith(
      "skillPool.batchDeleteFailed",
    );
  });
});

// ---------------------------------------------------------------------------
// handleRefresh error path
// ---------------------------------------------------------------------------
describe("useSkillPool — handleRefresh error", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.listSkillPoolSkills.mockResolvedValue([]);
    apiMocks.listSkillWorkspaces.mockResolvedValue([]);
    apiMocks.getPoolBuiltinNotice.mockResolvedValue({
      has_updates: false,
      fingerprint: "",
      total_changes: 0,
    });
    apiMocks.getBlockedHistory.mockResolvedValue([]);
    apiMocks.getSkillScanner.mockResolvedValue({});
    parseErrorDetailMock.mockReturnValue(null);
    hoisted.handleScanErrorMock.mockReturnValue(false);
    hoisted.checkScanWarningsMock.mockResolvedValue(undefined);
  });

  it("shows error when refresh fails", async () => {
    apiMocks.refreshSkillPool.mockRejectedValue(new Error("Refresh failed"));

    const { result } = await renderAndLoad();

    await act(async () => {
      await result.current.handleRefresh();
    });

    expect(messageMock.error).toHaveBeenCalledWith("Refresh failed");
    expect(result.current.loading).toBe(false);
  });

  it("shows generic error when refresh fails with non-Error", async () => {
    apiMocks.refreshSkillPool.mockRejectedValue("string error");

    const { result } = await renderAndLoad();

    await act(async () => {
      await result.current.handleRefresh();
    });

    expect(messageMock.error).toHaveBeenCalledWith("Failed to refresh");
  });
});

// ---------------------------------------------------------------------------
// Computed properties: sortedSkills, allTags, builtinNotice
// ---------------------------------------------------------------------------
describe("useSkillPool — computed properties", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.listSkillWorkspaces.mockResolvedValue([]);
    apiMocks.getPoolBuiltinNotice.mockResolvedValue({
      has_updates: false,
      fingerprint: "",
      total_changes: 0,
    });
    apiMocks.getBlockedHistory.mockResolvedValue([]);
    apiMocks.getSkillScanner.mockResolvedValue({});
    parseErrorDetailMock.mockReturnValue(null);
    hoisted.handleScanErrorMock.mockReturnValue(false);
    hoisted.checkScanWarningsMock.mockResolvedValue(undefined);
  });

  it("sortedSkills are sorted alphabetically by name", async () => {
    apiMocks.listSkillPoolSkills.mockResolvedValue([
      poolSkill({ name: "zebra" }),
      poolSkill({ name: "alpha" }),
      poolSkill({ name: "mango" }),
    ]);

    const { result } = renderHook(() => useSkillPool());
    await waitFor(() => expect(result.current.loading).toBe(false));

    const names = result.current.sortedSkills.map((s) => s.name);
    expect(names).toEqual(["alpha", "mango", "zebra"]);
  });

  it("allTags collects unique tags from all skills", async () => {
    apiMocks.listSkillPoolSkills.mockResolvedValue([
      poolSkill({ name: "a", tags: ["tag1", "tag2"] }),
      poolSkill({ name: "b", tags: ["tag2", "tag3"] }),
    ]);

    const { result } = renderHook(() => useSkillPool());
    await waitFor(() => expect(result.current.loading).toBe(false));

    expect(result.current.allTags).toEqual(["tag1", "tag2", "tag3"]);
  });

  it("hasUnseenBuiltinNotice is true when notice has unseen updates", async () => {
    apiMocks.listSkillPoolSkills.mockResolvedValue([]);
    apiMocks.getPoolBuiltinNotice.mockResolvedValue({
      has_updates: true,
      fingerprint: "fp-new",
      total_changes: 5,
    });

    const { result } = renderHook(() => useSkillPool());
    await waitFor(() => expect(result.current.loading).toBe(false));

    expect(result.current.hasUnseenBuiltinNotice).toBe(true);
    expect(result.current.builtinNoticeTotal).toBe(5);
  });

  it("hasUnseenBuiltinNotice is false when fingerprint matches ack", async () => {
    apiMocks.listSkillPoolSkills.mockResolvedValue([]);
    apiMocks.getPoolBuiltinNotice.mockResolvedValue({
      has_updates: true,
      fingerprint: "fp-seen",
      total_changes: 2,
    });

    // Pre-set the ack in localStorage
    localStorage.setItem("qwenpaw.skill-pool.builtin-notice.ack", "fp-seen");

    const { result } = renderHook(() => useSkillPool());
    await waitFor(() => expect(result.current.loading).toBe(false));

    expect(result.current.hasUnseenBuiltinNotice).toBe(false);

    // Cleanup
    localStorage.removeItem("qwenpaw.skill-pool.builtin-notice.ack");
  });

  it("keeps the outdated reminder after filtering and viewing builtin updates", async () => {
    apiMocks.listPoolBuiltinSources.mockResolvedValue([]);
    const notice = {
      has_updates: true,
      fingerprint: "fp-outdated",
      total_changes: 1,
      updated: [{ name: "browser", status: "outdated" }],
    };
    const { result } = await renderAndLoad({
      skills: [{ name: "browser", source: "builtin", sync_status: "outdated" }],
      notice,
    });

    expect(result.current.hasBuiltinVersionUpdates).toBe(true);

    act(() => result.current.setSearchQuery("no matching skills"));

    expect(result.current.sortedSkills).toEqual([]);
    expect(result.current.hasBuiltinVersionUpdates).toBe(true);

    await act(async () => {
      await result.current.openImportBuiltin();
    });

    expect(result.current.hasUnseenBuiltinNotice).toBe(false);
    expect(result.current.hasBuiltinVersionUpdates).toBe(true);

    act(() => result.current.closeImportBuiltin());

    expect(result.current.hasBuiltinVersionUpdates).toBe(true);
    localStorage.removeItem("qwenpaw.skill-pool.builtin-notice.ack");
  });

  it("clears the version reminder even when old removed skills remain", async () => {
    const { result } = await renderAndLoad({
      skills: [{ name: "browser", source: "builtin", sync_status: "outdated" }],
      notice: {
        has_updates: true,
        fingerprint: "before-update",
        total_changes: 1,
        updated: [{ name: "browser", status: "outdated" }],
      },
    });

    expect(result.current.hasBuiltinVersionUpdates).toBe(true);

    apiMocks.refreshSkillPool.mockResolvedValue([
      poolSkill({ name: "browser", source: "builtin", sync_status: "synced" }),
      poolSkill({ name: "legacy", source: "builtin", sync_status: "removed" }),
    ]);
    apiMocks.getPoolBuiltinNotice.mockResolvedValue({
      has_updates: true,
      fingerprint: "removed-source",
      total_changes: 1,
      updated: [],
      removed: [{ name: "legacy" }],
    });
    await act(async () => {
      await result.current.handleRefresh();
    });

    expect(result.current.hasBuiltinVersionUpdates).toBe(false);
    expect(result.current.hasUnseenBuiltinNotice).toBe(true);
  });

  it.each(["missing", "conflict", "current"])(
    "does not flag %s builtin notices as version updates",
    async (status) => {
      const { result } = await renderAndLoad({
        notice: {
          has_updates: true,
          fingerprint: `notice-${status}`,
          total_changes: 1,
          added: [{ name: "browser", status }],
          updated: [{ name: "other", status }],
        },
      });

      expect(result.current.hasBuiltinVersionUpdates).toBe(false);
      expect(result.current.hasUnseenBuiltinNotice).toBe(true);
    },
  );

  it("recognizes a newer source version even without an old notice baseline", async () => {
    const { result } = await renderAndLoad({
      notice: {
        has_updates: true,
        fingerprint: "new-baseline",
        total_changes: 1,
        added: [{ name: "browser", status: "outdated" }],
      },
    });

    expect(result.current.hasBuiltinVersionUpdates).toBe(true);
  });

  it("ignores stale pool status when no newer builtin version is available", async () => {
    const { result } = await renderAndLoad({
      skills: [{ name: "legacy", source: "builtin", sync_status: "outdated" }],
    });

    expect(result.current.hasBuiltinVersionUpdates).toBe(false);
  });

  it("workspaces are loaded and available", async () => {
    apiMocks.listSkillPoolSkills.mockResolvedValue([]);
    apiMocks.listSkillWorkspaces.mockResolvedValue([
      { agent_id: "ws-1", agent_name: "Workspace 1" },
      { agent_id: "ws-2", agent_name: "Workspace 2" },
    ]);

    const { result } = renderHook(() => useSkillPool());
    await waitFor(() => expect(result.current.loading).toBe(false));

    expect(result.current.workspaces).toHaveLength(2);
  });

  it("builtinLanguage is 'en' when i18n language is 'en'", async () => {
    apiMocks.listSkillPoolSkills.mockResolvedValue([]);

    const { result } = renderHook(() => useSkillPool());
    await waitFor(() => expect(result.current.loading).toBe(false));

    expect(result.current.builtinLanguage).toBe("en");
  });
});

// ---------------------------------------------------------------------------
// handleDelete edge cases
// ---------------------------------------------------------------------------
describe("useSkillPool — handleDelete edge cases", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.listSkillPoolSkills.mockResolvedValue([]);
    apiMocks.listSkillWorkspaces.mockResolvedValue([]);
    apiMocks.getPoolBuiltinNotice.mockResolvedValue({
      has_updates: false,
      fingerprint: "",
      total_changes: 0,
    });
    apiMocks.getBlockedHistory.mockResolvedValue([]);
    apiMocks.getSkillScanner.mockResolvedValue({});
    parseErrorDetailMock.mockReturnValue(null);
    hoisted.handleScanErrorMock.mockReturnValue(false);
    hoisted.checkScanWarningsMock.mockResolvedValue(undefined);
  });

  it("delete external skill shows external confirm message", async () => {
    hoisted.modalConfirmMock.mockImplementation(
      (opts: { onOk: () => void }) => {
        opts.onOk();
      },
    );
    apiMocks.deleteSkillPoolSkill.mockResolvedValue(undefined);

    const { result } = await renderAndLoad();

    await act(async () => {
      await result.current.handleDelete(
        poolSkill({
          name: "ext-skill",
          external: true,
          external_path: "/path/to/skill",
        }),
      );
    });

    expect(apiMocks.deleteSkillPoolSkill).toHaveBeenCalledWith("ext-skill");
  });

  it("delete builtin skill shows builtin confirm message", async () => {
    hoisted.modalConfirmMock.mockImplementation(
      (opts: { onOk: () => void }) => {
        opts.onOk();
      },
    );
    apiMocks.deleteSkillPoolSkill.mockResolvedValue(undefined);

    const { result } = await renderAndLoad();

    await act(async () => {
      await result.current.handleDelete(
        poolSkill({ name: "builtin-skill", source: "builtin" }),
      );
    });

    expect(apiMocks.deleteSkillPoolSkill).toHaveBeenCalledWith("builtin-skill");
  });
});

describe("guarded builtin update", () => {
  const item = {
    name: "docx",
    source: "builtin",
    sync_status: "outdated" as const,
    version_text: "1",
    latest_version_text: "2",
  };
  beforeEach(() => vi.clearAllMocks());
  it.each([true, false])(
    "restores the update trigger after Escape unless focus moved (moved=%s)",
    async (moved) => {
      const { result } = await renderAndLoad({ skills: [item] });
      const opener = document.createElement("button");
      const other = document.createElement("button");
      document.body.append(opener, other);
      try {
        hoisted.modalConfirmMock.mockImplementationOnce((options) => {
          options.afterClose();
          options.onCancel();
          if (moved) other.focus();
        });
        await act(async () => {
          await result.current.updateBuiltin(item, opener);
        });
        await new Promise<void>((resolve) =>
          requestAnimationFrame(() => resolve()),
        );
        expect(moved ? other : opener).toHaveFocus();
        expect(apiMocks.updatePoolBuiltin).not.toHaveBeenCalled();
      } finally {
        opener.remove();
        other.remove();
      }
    },
  );
  it.each(["cancel", "skip", "error", "ok"])("%s", async (outcome) => {
    const { result } = await renderAndLoad({ skills: [item] });
    hoisted.modalConfirmMock.mockImplementationOnce((o) =>
      outcome === "cancel" ? o.onCancel() : o.onOk(),
    );
    if (outcome === "error")
      apiMocks.updatePoolBuiltin.mockRejectedValueOnce(new Error("offline"));
    else if (outcome !== "cancel")
      apiMocks.updatePoolBuiltin.mockResolvedValueOnce(
        outcome === "ok" ? { name: "docx" } : {},
      );
    await act(async () => {
      await result.current.updateBuiltin(item);
    });
    if (outcome === "cancel")
      expect(apiMocks.updatePoolBuiltin).not.toHaveBeenCalled();
    else
      expect(apiMocks.updatePoolBuiltin).toHaveBeenCalledWith("docx", "", true);
    expect(messageMock.success).toHaveBeenCalledTimes(outcome === "ok" ? 1 : 0);
    if (outcome === "skip") expect(messageMock.warning).toHaveBeenCalled();
    if (outcome === "error")
      expect(messageMock.error).toHaveBeenCalledWith("offline");
  });
  it("ignores a late confirmation after update eligibility is revoked", async () => {
    const { result } = await renderAndLoad({ skills: [item] });
    let confirm!: () => void;
    hoisted.modalConfirmMock.mockImplementationOnce((options) => {
      confirm = options.onOk;
    });
    const pending = result.current.updateBuiltin(item);
    expect(hoisted.modalConfirmMock).toHaveBeenCalledOnce();
    apiMocks.listSkillPoolSkills.mockResolvedValueOnce([
      poolSkill({ ...item, sync_status: "conflict" }),
    ]);
    await act(async () => {
      await result.current.retryLoad();
    });
    await act(async () => {
      confirm();
      await pending;
    });
    expect(apiMocks.updatePoolBuiltin).not.toHaveBeenCalled();
    expect(result.current.skills[0].sync_status).toBe("conflict");
  });
  it("does not upgrade a custom or current skill", async () => {
    const { result } = await renderAndLoad();
    await act(async () => {
      await result.current.updateBuiltin({ ...item, source: "customized" });
      await result.current.updateBuiltin({ ...item, sync_status: "synced" });
    });
    expect(hoisted.modalConfirmMock).not.toHaveBeenCalled();
    expect(apiMocks.updatePoolBuiltin).not.toHaveBeenCalled();
  });
});
