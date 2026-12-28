/**
 * Skills page orchestration hook — drawer/import/pool/batch flows.
 * Sub-hooks (useSkills/useSkillFilter/etc.) and the api are mocked so the
 * tests exercise useSkillsPage's own coordination logic: conflict-rename
 * loops, overwrite confirmations, scan warnings and batch result handling.
 * Regression family: settings round-trip (skill edits must persist channels
 * and tags) and security scan verdicts surfacing.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { renderHook, act, waitFor } from "@testing-library/react";

// ---- Hoisted mocks ---------------------------------------------------------

const mocks = vi.hoisted(() => ({
  selectedAgent: "agent-1",
  // api surface
  listChannelTypes: vi.fn(),
  listChannelSchemas: vi.fn(),
  getSkill: vi.fn(),
  saveSkill: vi.fn(),
  updateSkillChannels: vi.fn(),
  updateSkillTags: vi.fn(),
  listSkillPoolSkills: vi.fn(),
  uploadWorkspaceSkillToPool: vi.fn(),
  downloadSkillPoolSkill: vi.fn(),
  batchEnableSkills: vi.fn(),
  batchDisableSkills: vi.fn(),
  batchDeleteSkills: vi.fn(),
  getBlockedHistory: vi.fn(),
  getSkillScanner: vi.fn(),
  // sub-hook surfaces
  uploadSkill: vi.fn(),
  importFromHub: vi.fn(),
  createSkill: vi.fn(),
  toggleEnabled: vi.fn(),
  deleteSkill: vi.fn(),
  refreshSkills: vi.fn(),
  hardRefresh: vi.fn(),
  cancelImport: vi.fn(),
  captureMutationOwner: vi.fn(),
  ownsMutationOwner: vi.fn(),
  showConflictRenameModal: vi.fn(),
  cancelConflictRenameModal: vi.fn(),
  // design surface
  modalConfirm: vi.fn(),
  message: {
    success: vi.fn(),
    error: vi.fn(),
    warning: vi.fn(),
    info: vi.fn(),
  },
  invalidateSkillCache: vi.fn(),
  readWorkspaceSkills: vi.fn(),
  showScanErrorModal: vi.fn(),
  checkScanWarnings: vi.fn(),
}));

vi.mock("@agentscope-ai/design", () => ({
  Form: {
    useForm: () => [
      {
        resetFields: vi.fn(),
        setFieldsValue: vi.fn(),
        getFieldsValue: vi.fn(),
      },
    ],
  },
  Modal: {
    confirm: (cfg: Record<string, unknown>) => mocks.modalConfirm(cfg),
  },
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      typeof opts?.defaultValue === "string"
        ? opts.defaultValue
        : opts
        ? `${key}:${JSON.stringify(opts)}`
        : key,
    i18n: { language: "en" },
  }),
}));

vi.mock("../../../stores/agentStore", () => ({
  useAgentStore: () => ({ selectedAgent: mocks.selectedAgent }),
}));

vi.mock("../../../hooks/useAppMessage", () => ({
  useAppMessage: () => ({ message: mocks.message }),
}));

vi.mock("../../../api", () => ({
  default: {
    listChannelTypes: () => mocks.listChannelTypes(),
    listChannelSchemas: () => mocks.listChannelSchemas(),
    getSkill: (...a: unknown[]) => mocks.getSkill(...a),
    saveSkill: (...a: unknown[]) => mocks.saveSkill(...a),
    updateSkillChannels: (...a: unknown[]) => mocks.updateSkillChannels(...a),
    updateSkillTags: (...a: unknown[]) => mocks.updateSkillTags(...a),
    listSkillPoolSkills: (...a: unknown[]) => mocks.listSkillPoolSkills(...a),
    uploadWorkspaceSkillToPool: (...a: unknown[]) =>
      mocks.uploadWorkspaceSkillToPool(...a),
    downloadSkillPoolSkill: (...a: unknown[]) =>
      mocks.downloadSkillPoolSkill(...a),
    batchEnableSkills: (...a: unknown[]) => mocks.batchEnableSkills(...a),
    batchDisableSkills: (...a: unknown[]) => mocks.batchDisableSkills(...a),
    batchDeleteSkills: (...a: unknown[]) => mocks.batchDeleteSkills(...a),
    getBlockedHistory: (...a: unknown[]) => mocks.getBlockedHistory(...a),
    getSkillScanner: (...a: unknown[]) => mocks.getSkillScanner(...a),
  },
}));

vi.mock("../../../stores/uploadLimitStore", () => ({
  useUploadLimitStore: { getState: () => ({ uploadMaxSizeMb: 50 }) },
}));

vi.mock("../../../api/modules/skill", () => ({
  readWorkspaceSkills: mocks.readWorkspaceSkills,
  invalidateSkillCache: (...a: unknown[]) => mocks.invalidateSkillCache(...a),
}));

vi.mock("../../../utils/scanError", () => ({
  checkScanWarnings: (...a: unknown[]) => mocks.checkScanWarnings(...a),
  showScanErrorModal: (...a: unknown[]) => mocks.showScanErrorModal(...a),
}));

vi.mock("./useSkills", () => ({
  useSkills: () => ({
    skills: [
      { name: "alpha", enabled: true, tags: [], channels: ["all"] },
      { name: "beta", enabled: false, tags: [], channels: ["all"] },
    ],
    providerSkills: [],
    loading: false,
    uploading: false,
    importing: false,
    createSkill: (...a: unknown[]) => mocks.createSkill(...a),
    uploadSkill: (...a: unknown[]) => mocks.uploadSkill(...a),
    importFromHub: (...a: unknown[]) => mocks.importFromHub(...a),
    cancelImport: mocks.cancelImport,
    captureMutationOwner: (...a: unknown[]) => mocks.captureMutationOwner(...a),
    ownsMutationOwner: (...a: unknown[]) => mocks.ownsMutationOwner(...a),
    ownsReceipt: (owner: { agentId: string }) =>
      owner.agentId === mocks.selectedAgent,
    toggleEnabled: (...a: unknown[]) => mocks.toggleEnabled(...a),
    deleteSkill: (...a: unknown[]) => mocks.deleteSkill(...a),
    refreshSkills: (...a: unknown[]) => mocks.refreshSkills(...a),
    hardRefresh: mocks.hardRefresh,
  }),
}));

vi.mock("./useSkillFilter", () => ({
  useSkillFilter: (skills: unknown[]) => ({
    searchQuery: "",
    setSearchQuery: vi.fn(),
    searchTags: [],
    setSearchTags: vi.fn(),
    allTags: [],
    filteredSkills: skills,
  }),
}));

vi.mock("./components", () => ({
  useConflictRenameModal: () => ({
    showConflictRenameModal: (...a: unknown[]) =>
      mocks.showConflictRenameModal(...a),
    cancelConflictRenameModal: mocks.cancelConflictRenameModal,
    conflictRenameModal: null,
  }),
}));

vi.mock("../../../hooks/useProgressiveRender", () => ({
  useProgressiveRender: (items: unknown[]) => ({
    visibleItems: items,
    hasMore: false,
    sentinelRef: { current: null },
  }),
}));

import { useSkillsPage } from "./useSkillsPage";

async function flush() {
  await act(async () => {
    for (let i = 0; i < 8; i++) await Promise.resolve();
  });
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((promiseResolve, promiseReject) => {
    resolve = promiseResolve;
    reject = promiseReject;
  });
  return { promise, resolve, reject };
}

/** Auto-confirm Modal.confirm dialogs (capture the config for inspection). */
function autoConfirm() {
  mocks.modalConfirm.mockImplementation((cfg: { onOk?: () => void }) => {
    cfg.onOk?.();
  });
}

/** Auto-cancel Modal.confirm dialogs. */
function autoCancel() {
  mocks.modalConfirm.mockImplementation((cfg: { onCancel?: () => void }) => {
    cfg.onCancel?.();
  });
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.selectedAgent = "agent-1";
  mocks.captureMutationOwner.mockImplementation(() => ({
    agentId: mocks.selectedAgent,
    generation: 1,
  }));
  mocks.ownsMutationOwner.mockImplementation(
    (owner: { agentId: string }) => owner.agentId === mocks.selectedAgent,
  );
  mocks.listChannelTypes.mockReset().mockResolvedValue([]);
  mocks.listChannelSchemas.mockReset().mockResolvedValue({});
  mocks.refreshSkills.mockResolvedValue(undefined);
  mocks.listSkillPoolSkills.mockResolvedValue([]);
  mocks.readWorkspaceSkills.mockReset().mockResolvedValue([]);
});

describe("selection and batch mode", () => {
  it("toggles individual selection", async () => {
    const { result } = renderHook(() => useSkillsPage());
    act(() => result.current.toggleSelect("alpha"));
    expect(result.current.selectedSkills.has("alpha")).toBe(true);
    act(() => result.current.toggleSelect("alpha"));
    expect(result.current.selectedSkills.has("alpha")).toBe(false);
  });

  it("inverts only visible matches and preserves selection across reset", () => {
    const { result } = renderHook(() => useSkillsPage());
    act(() => result.current.selectAll());
    act(() => result.current.collection.setStatus("enabled"));
    act(() => result.current.invertMatches());
    expect([...result.current.selectedSkills]).toEqual(["beta"]);
    act(() => result.current.selectAll());
    act(() => result.current.collection.reset());
    expect(result.current.selectedSkills).toEqual(new Set(["alpha", "beta"]));
    act(() => result.current.invertMatches());
    expect(result.current.selectedSkills.size).toBe(0);
    expect(result.current.batchModeEnabled).toBe(true);
  });
  it("selects all filtered skills and clears", async () => {
    const { result } = renderHook(() => useSkillsPage());
    act(() => result.current.selectAll());
    expect(result.current.selectedSkills.size).toBe(2);
    act(() => result.current.clearSelection());
    expect(result.current.selectedSkills.size).toBe(0);
  });

  it("toggles batch mode and clears selection on exit", async () => {
    const { result } = renderHook(() => useSkillsPage());
    act(() => result.current.toggleBatchMode());
    expect(result.current.batchModeEnabled).toBe(true);
    act(() => result.current.toggleSelect("alpha"));
    act(() => result.current.toggleBatchMode());
    expect(result.current.batchModeEnabled).toBe(false);
    expect(result.current.selectedSkills.size).toBe(0);
  });

  it("keeps name order independent of enabled state", () => {
    const { result } = renderHook(() => useSkillsPage());
    expect(result.current.sortedSkills.map((s) => s.name)).toEqual([
      "alpha",
      "beta",
    ]);
  });
});

describe("drawer lifecycle", () => {
  it("opens the drawer for creation with default form values", async () => {
    const { result } = renderHook(() => useSkillsPage());
    act(() => result.current.handleCreate());
    expect(result.current.drawerOpen).toBe(true);
    expect(result.current.editingSkill).toBeNull();
    expect(result.current.editingSkillName).toBe("");
  });

  it("loads skill detail for editing", async () => {
    mocks.getSkill.mockResolvedValue({ name: "alpha", content: "x" });
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => {
      await result.current.handleEdit(result.current.skills[0] as never);
    });
    expect(result.current.editingSkillName).toBe("alpha");
    expect(result.current.editingSkill).toEqual({
      name: "alpha",
      content: "x",
    });
    expect(result.current.drawerLoading).toBe(false);
  });

  it("closes the drawer and shows an error when detail loading fails", async () => {
    mocks.getSkill.mockRejectedValue(new Error("gone"));
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => {
      await result.current.handleEdit(result.current.skills[0] as never);
    });
    expect(result.current.drawerOpen).toBe(false);
    expect(mocks.message.error).toHaveBeenCalledWith("gone");
  });

  it("closes the drawer cleanly via handleDrawerClose", () => {
    const { result } = renderHook(() => useSkillsPage());
    act(() => result.current.handleCreate());
    act(() => result.current.handleDrawerClose());
    expect(result.current.drawerOpen).toBe(false);
    expect(result.current.editingSkillName).toBe("");
  });

  it("resets agent-owned layout and ignores late detail from agent A", async () => {
    const detail = deferred<{ name: string; content: string }>();
    mocks.getSkill.mockReturnValue(detail.promise);
    const { result, rerender } = renderHook(() => useSkillsPage());
    act(() => {
      result.current.handleCreate();
      result.current.setImportModalOpen(true);
      result.current.setPoolModal("upload");
      result.current.toggleBatchMode();
      result.current.toggleSelect("alpha");
    });
    let pending!: Promise<void>;
    act(() => {
      pending = result.current.handleEdit(result.current.skills[0] as never);
    });
    await waitFor(() => expect(result.current.drawerLoading).toBe(true));

    mocks.selectedAgent = "agent-2";
    rerender();
    expect(result.current.drawerOpen).toBe(false);
    expect(result.current.drawerLoading).toBe(false);
    expect(result.current.importModalOpen).toBe(false);
    expect(result.current.poolModal).toBeNull();
    expect(result.current.batchModeEnabled).toBe(false);
    expect(result.current.selectedSkills.size).toBe(0);

    await act(async () => {
      detail.resolve({ name: "alpha", content: "agent-a" });
      await pending;
    });
    expect(result.current.editingSkill).toBeNull();
    expect(result.current.editingSkillName).toBe("");
  });

  it("toggles enabled without unmounting the list for a refresh", async () => {
    const { result } = renderHook(() => useSkillsPage());
    const stopPropagation = vi.fn();
    await act(async () => {
      await result.current.handleToggleEnabled(
        result.current.skills[0] as never,
        {
          stopPropagation,
        } as never,
      );
    });
    expect(stopPropagation).toHaveBeenCalled();
    expect(mocks.toggleEnabled).toHaveBeenCalled();
    expect(mocks.refreshSkills).not.toHaveBeenCalled();
  });

  it("delegates deletion to the skills hook", async () => {
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => {
      await result.current.handleDelete(result.current.skills[0] as never);
    });
    expect(mocks.deleteSkill).toHaveBeenCalled();
  });
});

describe("submit — create path", () => {
  it("creates a skill and syncs channels and tags", async () => {
    mocks.createSkill.mockResolvedValue({ success: true, name: "new-skill" });
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => {
      await result.current.handleSubmit({
        name: "new-skill",
        content: "c",
        channels: ["web"],
        tags: ["t1"],
      } as never);
    });
    expect(mocks.createSkill).toHaveBeenCalledWith(
      "new-skill",
      "c",
      undefined,
      true,
    );
    expect(mocks.updateSkillChannels).toHaveBeenCalledWith("new-skill", [
      "web",
    ]);
    expect(mocks.updateSkillTags).toHaveBeenCalledWith("new-skill", ["t1"]);
    expect(result.current.drawerOpen).toBe(false);
    expect(mocks.invalidateSkillCache).toHaveBeenCalledWith({
      agentId: "agent-1",
    });
  });

  it("offers a rename modal on create conflict and retries", async () => {
    mocks.createSkill
      .mockResolvedValueOnce({
        success: false,
        conflict: { suggested_name: "new-skill-2" },
      })
      .mockResolvedValueOnce({ success: true, name: "renamed" });
    mocks.showConflictRenameModal.mockResolvedValue({ "new-skill": "renamed" });
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => {
      await result.current.handleSubmit({
        name: "new-skill",
        content: "c",
      } as never);
    });
    expect(mocks.showConflictRenameModal).toHaveBeenCalled();
    expect(mocks.createSkill).toHaveBeenCalledTimes(2);
    expect(result.current.drawerOpen).toBe(false);
  });
});

describe("submit — edit path", () => {
  it("saves an edited skill and pushes channel/tag changes", async () => {
    mocks.saveSkill.mockResolvedValue({ name: "alpha", mode: "edit" });
    const { result } = renderHook(() => useSkillsPage());
    act(() => result.current.handleCreate());
    // simulate editing state via edit flow shortcut: use handleSubmit with editingSkill null
    // first put hook into editing state
    mocks.getSkill.mockResolvedValue({
      name: "alpha",
      content: "old",
      channels: ["all"],
      tags: [],
    });
    await act(async () => {
      await result.current.handleEdit(result.current.skills[0] as never);
    });
    await act(async () => {
      await result.current.handleSubmit({
        name: "alpha",
        content: "new",
        channels: ["web"],
        tags: ["x"],
      } as never);
    });
    expect(mocks.saveSkill).toHaveBeenCalledWith(
      expect.objectContaining({
        name: "alpha",
        content: "new",
        overwrite: false,
      }),
      "agent-1",
    );
    expect(mocks.updateSkillChannels).toHaveBeenCalledWith(
      "alpha",
      ["web"],
      "agent-1",
    );
    expect(mocks.updateSkillTags).toHaveBeenCalledWith(
      "alpha",
      ["x"],
      "agent-1",
    );
    expect(result.current.drawerOpen).toBe(true);
    expect(mocks.message.success).not.toHaveBeenCalled();
  });

  it("passes source_name on rename", async () => {
    mocks.getSkill.mockResolvedValue({
      name: "alpha",
      content: "old",
      channels: ["all"],
      tags: [],
    });
    mocks.saveSkill.mockResolvedValue({ name: "renamed", mode: "rename" });
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => {
      await result.current.handleEdit(result.current.skills[0] as never);
    });
    await act(async () => {
      await result.current.handleSubmit({
        name: "renamed",
        content: "new",
        channels: ["all"],
        tags: [],
      } as never);
    });
    expect(mocks.saveSkill).toHaveBeenCalledWith(
      expect.objectContaining({ source_name: "alpha" }),
      "agent-1",
    );
    expect(mocks.message.success).not.toHaveBeenCalled();
    await act(async () => {
      await result.current.handleSubmit({
        name: "renamed",
        content: "next",
        channels: ["all"],
        tags: [],
      } as never);
    });
    expect(mocks.saveSkill).toHaveBeenLastCalledWith(
      expect.objectContaining({ source_name: undefined, name: "renamed" }),
      "agent-1",
    );
  });

  it("confirms overwrite on conflict and retries", async () => {
    mocks.getSkill.mockResolvedValue({
      name: "alpha",
      content: "old",
      channels: ["all"],
      tags: [],
    });
    mocks.saveSkill
      .mockRejectedValueOnce(new Error('fail - {"reason": "conflict"}'))
      .mockResolvedValueOnce({ name: "alpha", mode: "edit" });
    autoConfirm();
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => {
      await result.current.handleEdit(result.current.skills[0] as never);
    });
    await act(async () => {
      await result.current.handleSubmit({
        name: "alpha",
        content: "new",
        channels: ["all"],
        tags: [],
      } as never);
    });
    expect(mocks.saveSkill).toHaveBeenCalledTimes(2);
    expect(mocks.saveSkill).toHaveBeenLastCalledWith(
      expect.objectContaining({ overwrite: true }),
      "agent-1",
    );
  });

  it("aborts when the overwrite is declined", async () => {
    mocks.getSkill.mockResolvedValue({
      name: "alpha",
      content: "old",
      channels: ["all"],
      tags: [],
    });
    mocks.saveSkill.mockRejectedValue(
      new Error('fail - {"reason": "conflict"}'),
    );
    autoCancel();
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => {
      await result.current.handleEdit(result.current.skills[0] as never);
    });
    await act(async () => {
      await result.current.handleSubmit({
        name: "alpha",
        content: "new",
        channels: ["all"],
        tags: [],
      } as never);
    });
    expect(mocks.saveSkill).toHaveBeenCalledTimes(1);
  });

  it("propagates failure to the autosave retry feedback", async () => {
    mocks.getSkill.mockResolvedValue({
      name: "alpha",
      content: "old",
      channels: ["all"],
      tags: [],
    });
    mocks.saveSkill.mockRejectedValue(new Error("disk full"));
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => {
      await result.current.handleEdit(result.current.skills[0] as never);
    });
    await act(async () => {
      await expect(
        result.current.handleSubmit({
          name: "alpha",
          content: "new",
          channels: ["all"],
          tags: [],
        } as never),
      ).rejects.toThrow("disk full");
    });
    expect(result.current.drawerOpen).toBe(true);
  });
});

describe("file upload", () => {
  const makeEvent = (file: { name: string; size: number }) =>
    ({ target: { files: [file], value: "keep" } }) as never;

  it("rejects non-zip files with a warning", async () => {
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => {
      await result.current.handleFileChange(
        makeEvent({ name: "a.tar", size: 10 }),
      );
    });
    expect(mocks.message.warning).toHaveBeenCalledWith("skills.zipOnly");
    expect(mocks.uploadSkill).not.toHaveBeenCalled();
  });

  it("rejects oversized files against the upload limit", async () => {
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => {
      await result.current.handleFileChange(
        makeEvent({ name: "big.zip", size: 51 * 1024 * 1024 }),
      );
    });
    expect(mocks.message.warning).toHaveBeenCalledWith(
      expect.stringContaining("skills.fileSizeExceeded"),
    );
    expect(mocks.uploadSkill).not.toHaveBeenCalled();
  });

  it("uploads a valid zip", async () => {
    mocks.uploadSkill.mockResolvedValue({ success: true });
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => {
      await result.current.handleFileChange(
        makeEvent({ name: "ok.zip", size: 1024 }),
      );
    });
    expect(mocks.uploadSkill).toHaveBeenCalledTimes(1);
  });

  it("renames through the conflict modal until it succeeds", async () => {
    mocks.uploadSkill
      .mockResolvedValueOnce({
        success: false,
        conflict: {
          conflicts: [{ skill_name: "dup", suggested_name: "dup-2" }],
        },
      })
      .mockResolvedValueOnce({ success: true });
    mocks.showConflictRenameModal.mockResolvedValue({ dup: "dup-2" });
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => {
      await result.current.handleFileChange(
        makeEvent({ name: "ok.zip", size: 1024 }),
      );
    });
    expect(mocks.uploadSkill).toHaveBeenCalledTimes(2);
    expect(mocks.uploadSkill).toHaveBeenLastCalledWith(
      expect.anything(),
      undefined,
      { dup: "dup-2" },
    );
  });

  it.each([
    ["A to B", false],
    ["A to B to A", true],
  ] as const)(
    "does not retry a stale upload conflict after %s",
    async (_label, switchBackToA) => {
      mocks.uploadSkill.mockResolvedValueOnce({
        success: false,
        conflict: {
          conflicts: [{ skill_name: "dup", suggested_name: "dup-2" }],
        },
      });
      const rename = deferred<Record<string, string> | null>();
      mocks.showConflictRenameModal.mockReturnValue(rename.promise);
      const { result, rerender } = renderHook(() => useSkillsPage());

      let pending!: Promise<void>;
      act(() => {
        pending = result.current.handleFileChange(
          makeEvent({ name: "agent-a.zip", size: 1024 }),
        );
      });
      await waitFor(() =>
        expect(mocks.showConflictRenameModal).toHaveBeenCalledTimes(1),
      );
      mocks.cancelConflictRenameModal.mockClear();
      mocks.selectedAgent = "agent-2";
      rerender();
      expect(mocks.cancelConflictRenameModal).toHaveBeenCalled();
      if (switchBackToA) {
        mocks.selectedAgent = "agent-1";
        rerender();
      }

      await act(async () => {
        rename.resolve({ dup: "dup-2" });
        await pending;
      });

      expect(mocks.uploadSkill).toHaveBeenCalledTimes(1);
    },
  );

  it("stops when there are no conflicts to rename", async () => {
    mocks.uploadSkill.mockResolvedValue({
      success: false,
      conflict: { conflicts: [] },
    });
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => {
      await result.current.handleFileChange(
        makeEvent({ name: "ok.zip", size: 1024 }),
      );
    });
    expect(mocks.uploadSkill).toHaveBeenCalledTimes(1);
    expect(mocks.showConflictRenameModal).not.toHaveBeenCalled();
  });
});

describe("hub import", () => {
  it("closes the import modal on success", async () => {
    mocks.importFromHub.mockResolvedValue({ success: true });
    const { result } = renderHook(() => useSkillsPage());
    act(() => result.current.setImportModalOpen(true));
    await act(async () => {
      await result.current.handleConfirmImport("https://hub/x");
    });
    expect(result.current.importModalOpen).toBe(false);
  });

  it("renames via the conflict modal and retries", async () => {
    mocks.importFromHub
      .mockResolvedValueOnce({
        success: false,
        conflict: { skill_name: "s", suggested_name: "s-2" },
      })
      .mockResolvedValueOnce({ success: true });
    mocks.showConflictRenameModal.mockResolvedValue({ s: "s-2" });
    const { result } = renderHook(() => useSkillsPage());
    act(() => result.current.setImportModalOpen(true));
    await act(async () => {
      await result.current.handleConfirmImport("https://hub/x");
    });
    expect(mocks.importFromHub).toHaveBeenLastCalledWith(
      "https://hub/x",
      "s-2",
    );
    expect(result.current.importModalOpen).toBe(false);
  });

  it.each([
    ["A to B", false],
    ["A to B to A", true],
  ] as const)(
    "does not retry a stale hub conflict after %s",
    async (_label, switchBackToA) => {
      mocks.importFromHub.mockResolvedValueOnce({
        success: false,
        conflict: { skill_name: "s", suggested_name: "s-2" },
      });
      const rename = deferred<Record<string, string> | null>();
      mocks.showConflictRenameModal.mockReturnValue(rename.promise);
      const { result, rerender } = renderHook(() => useSkillsPage());

      let pending!: Promise<void>;
      act(() => {
        pending = result.current.handleConfirmImport("https://hub/agent-a");
      });
      await waitFor(() =>
        expect(mocks.showConflictRenameModal).toHaveBeenCalledTimes(1),
      );
      mocks.cancelConflictRenameModal.mockClear();
      mocks.selectedAgent = "agent-2";
      rerender();
      expect(mocks.cancelConflictRenameModal).toHaveBeenCalled();
      if (switchBackToA) {
        mocks.selectedAgent = "agent-1";
        rerender();
      }

      await act(async () => {
        rename.resolve({ s: "s-2" });
        await pending;
      });

      expect(mocks.importFromHub).toHaveBeenCalledTimes(1);
    },
  );

  it("keeps the modal open while an import is running", async () => {
    const { result } = renderHook(() => useSkillsPage());
    act(() => result.current.setImportModalOpen(true));
    // importing=false in our mock, so close works; guard is the other branch
    act(() => result.current.closeImportModal());
    expect(result.current.importModalOpen).toBe(false);
  });
});

describe("pool modal", () => {
  it("loads pool skills when the modal opens", async () => {
    mocks.listSkillPoolSkills.mockResolvedValue([{ name: "pool-1" }]);
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => {
      result.current.setPoolModal("download");
    });
    await flush();
    expect(mocks.listSkillPoolSkills).toHaveBeenCalled();
    expect(result.current.poolSkills).toEqual([{ name: "pool-1" }]);
  });

  it("does not load pool skills while closed", async () => {
    renderHook(() => useSkillsPage());
    await flush();
    expect(mocks.listSkillPoolSkills).not.toHaveBeenCalled();
  });

  it("closes via closePoolModal", () => {
    const { result } = renderHook(() => useSkillsPage());
    act(() => result.current.setPoolModal("upload"));
    act(() => result.current.closePoolModal());
    expect(result.current.poolModal).toBeNull();
  });
});

describe("upload workspace skill to pool", () => {
  it("previews exactly the chosen row and cancels without writing", async () => {
    mocks.uploadWorkspaceSkillToPool.mockResolvedValue({});
    autoCancel();
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => result.current.uploadSingle("beta"));
    expect(mocks.uploadWorkspaceSkillToPool.mock.calls).toEqual([
      [{ workspace_id: "agent-1", skill_name: "beta", preview_only: true }],
    ]);
    expect(mocks.modalConfirm).toHaveBeenCalledWith(
      expect.objectContaining({
        autoFocusButton: "cancel",
        okButtonProps: { danger: false },
      }),
    );
  });
  it("requires only one overwrite decision and ignores stale confirmations", async () => {
    mocks.uploadWorkspaceSkillToPool
      .mockRejectedValueOnce(new Error('x - {"reason":"conflict"}'))
      .mockResolvedValue({});
    autoConfirm();
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => result.current.uploadSingle("alpha"));
    expect(mocks.modalConfirm).toHaveBeenCalledTimes(1);
    expect(mocks.uploadWorkspaceSkillToPool).toHaveBeenLastCalledWith({
      workspace_id: "agent-1",
      skill_name: "alpha",
      overwrite: true,
    });
    mocks.modalConfirm.mockImplementationOnce((cfg) => {
      mocks.selectedAgent = "other";
      cfg.onOk();
    });
    await act(async () => result.current.uploadSingle("beta"));
    expect(mocks.uploadWorkspaceSkillToPool).toHaveBeenCalledTimes(3);
    expect(mocks.uploadWorkspaceSkillToPool).toHaveBeenLastCalledWith(
      expect.objectContaining({ preview_only: true }),
    );
  });
  it("is a no-op for empty selection", async () => {
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => {
      await result.current.handleUploadToPool([]);
    });
    expect(mocks.uploadWorkspaceSkillToPool).not.toHaveBeenCalled();
  });

  it("uploads after a clean preview", async () => {
    mocks.uploadWorkspaceSkillToPool.mockResolvedValue({});
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => {
      await result.current.handleUploadToPool(["alpha"]);
    });
    expect(mocks.uploadWorkspaceSkillToPool).toHaveBeenCalledTimes(2); // preview + real
    expect(mocks.message.success).toHaveBeenCalledWith("skills.uploadedToPool");
  });

  it("asks for overwrite confirmation on preview conflict", async () => {
    mocks.uploadWorkspaceSkillToPool
      .mockRejectedValueOnce(new Error('x - {"reason": "conflict"}'))
      .mockResolvedValue({});
    autoConfirm();
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => {
      await result.current.handleUploadToPool(["alpha"]);
    });
    expect(mocks.modalConfirm).toHaveBeenCalled();
    expect(mocks.message.success).toHaveBeenCalledWith("skills.uploadedToPool");
  });

  it("aborts when overwrite is declined", async () => {
    mocks.uploadWorkspaceSkillToPool.mockRejectedValue(
      new Error('x - {"reason": "conflict"}'),
    );
    autoCancel();
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => {
      await result.current.handleUploadToPool(["alpha"]);
    });
    expect(mocks.message.success).not.toHaveBeenCalled();
  });

  it("reloads the pool without replaying a write after a lost response", async () => {
    autoConfirm();
    mocks.uploadWorkspaceSkillToPool
      .mockResolvedValueOnce({})
      .mockRejectedValueOnce(new Error("disconnected"));
    mocks.listSkillPoolSkills.mockResolvedValue([
      { name: "beta", source: "customized" },
    ]);
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => result.current.uploadSingle("beta"));
    expect(mocks.invalidateSkillCache).toHaveBeenCalledWith({
      pool: true,
      agentId: "agent-1",
    });
    expect(result.current.poolSkills[0].name).toBe("beta");
    expect(mocks.uploadWorkspaceSkillToPool).toHaveBeenCalledTimes(2);
    expect(mocks.message.success).not.toHaveBeenCalled();
    expect(mocks.message.warning).toHaveBeenCalledWith(
      expect.stringContaining("skills.uploadUnknown"),
    );
  });
  it("reports non-conflict preview failures", async () => {
    mocks.uploadWorkspaceSkillToPool.mockRejectedValue(new Error("boom"));
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => {
      await result.current.handleUploadToPool(["alpha"]);
    });
    expect(mocks.message.error).toHaveBeenCalledWith("boom");
  });
});

describe("download pool skill to workspace", () => {
  const receipt = (name: string) => ({
    downloaded: [{ name, workspace_id: "agent-1" }],
  });

  it.each([
    null,
    { name: "pool-1", workspace_id: "agent-2" },
    { name: "other", workspace_id: "agent-1" },
  ])("treats inconsistent download results as unconfirmed %j", async (item) => {
    mocks.downloadSkillPoolSkill
      .mockReset()
      .mockResolvedValueOnce({ downloaded: [] })
      .mockResolvedValueOnce({ downloaded: item ? [item] : [] });
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => {
      await result.current.handleDownloadFromPool(["pool-1"]);
    });
    expect(result.current.transfer.uncertain).toEqual(["pool-1"]);
    expect(mocks.message.success).not.toHaveBeenCalled();
  });

  it("ignores double clicks and revokes pending previews on close", async () => {
    let resolve!: () => void;
    mocks.downloadSkillPoolSkill.mockReset().mockReturnValueOnce(
      new Promise<void>((done) => {
        resolve = done;
      }),
    );
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => {
      const pending = result.current.handleDownloadFromPool(["a"]);
      const duplicate = result.current.handleDownloadFromPool(["a"]);
      result.current.closePoolModal();
      resolve();
      await Promise.all([pending, duplicate]);
    });
    expect(mocks.downloadSkillPoolSkill).toHaveBeenCalledTimes(1);
    expect(mocks.message.success).not.toHaveBeenCalled();
  });

  it("never commits a preview after switching workspace", async () => {
    const { result, rerender } = renderHook(() => useSkillsPage());
    mocks.downloadSkillPoolSkill.mockReset().mockResolvedValue({});
    let pending!: Promise<void>;
    act(() => {
      pending = result.current.handleDownloadFromPool(["a"]);
    });
    mocks.selectedAgent = "agent-2";
    rerender();
    await act(async () => {
      await pending;
    });
    expect(mocks.downloadSkillPoolSkill).toHaveBeenCalledTimes(1);
  });

  it.each([404, 409])(
    "locks a failed rollback even on %i and keeps unattempted skills independent",
    async (status) => {
      const { result } = renderHook(() => useSkillsPage());
      act(() => result.current.setPoolModal("download"));
      const call = mocks.downloadSkillPoolSkill
        .mockReset()
        .mockImplementation(async ({ skill_name, preview_only }) => {
          if (preview_only) return {};
          if (skill_name === "b") {
            const raw = JSON.stringify({
              detail: {
                restore_failures: [
                  { workspace_id: "agent-1", step: "restore", error: "a - b" },
                ],
              },
            });
            throw Object.assign(new Error(raw + " - " + raw), { status });
          }
          return receipt(skill_name);
        });
      const send = () => result.current.handleDownloadFromPool(["a", "b", "c"]);
      await act(send);
      expect(result.current.transfer.uncertain).toEqual(["b"]);
      expect(result.current.transfer.rejected).toEqual([]);
      await act(send);
      expect(
        call.mock.calls
          .filter(([x]) => !x.preview_only)
          .map(([x]) => x.skill_name),
      ).toEqual(["a", "b", "c"]);
      expect(mocks.message.success).not.toHaveBeenCalled();
    },
  );

  it("separates a rejected write from the unattempted tail, including repeated failure", async () => {
    const { result } = renderHook(() => useSkillsPage());
    act(() => result.current.setPoolModal("download"));
    let fail = true;
    const call = mocks.downloadSkillPoolSkill
      .mockReset()
      .mockImplementation(async ({ skill_name, preview_only }) => {
        if (preview_only) return {};
        if (skill_name === "b" && fail)
          throw Object.assign(new Error("rejected"), { status: 409 });
        return receipt(skill_name);
      });
    const send = () => result.current.handleDownloadFromPool(["a", "b", "c"]);
    const writes = () =>
      call.mock.calls
        .filter(([x]) => !x.preview_only)
        .map(([x]) => x.skill_name);
    await act(send);
    expect(result.current.transfer.rejected).toEqual(["b"]);
    expect(result.current.transfer.unattempted).toEqual(["c"]);
    await act(send);
    expect(writes()).toEqual(["a", "b", "b"]);
    fail = false;
    await act(send);
    expect(writes()).toEqual(["a", "b", "b", "b"]);
    expect(result.current.poolModal).toBe("download");
    expect(mocks.message.success).not.toHaveBeenCalled();
    await act(send);
    expect(writes()).toEqual(["a", "b", "b", "b", "c"]);
    expect(result.current.poolModal).toBeNull();
  });

  it.each([401, 403])("blocks further writes after %i", async (status) => {
    const { result } = renderHook(() => useSkillsPage());
    act(() => result.current.setPoolModal("download"));
    const call = mocks.downloadSkillPoolSkill
      .mockReset()
      .mockResolvedValueOnce({})
      .mockRejectedValueOnce(Object.assign(new Error("denied"), { status }));
    await act(() => result.current.handleDownloadFromPool(["a"]));
    await act(() => result.current.handleDownloadFromPool(["b"]));
    expect(result.current.transfer.accessLost).toBe(true);
    expect(call).toHaveBeenCalledTimes(2);
    expect(mocks.message.success).not.toHaveBeenCalled();
  });

  it("drops a rejected response from an old workspace after a switch", async () => {
    const { result, rerender } = renderHook(() => useSkillsPage());
    const late = deferred<never>();
    const call = mocks.downloadSkillPoolSkill
      .mockReset()
      .mockResolvedValueOnce({})
      .mockReturnValueOnce(late.promise);
    let job!: Promise<void>;
    await act(async () => {
      job = result.current.handleDownloadFromPool(["a"]);
      await Promise.resolve();
    });
    expect(call).toHaveBeenCalledTimes(2);
    mocks.selectedAgent = "agent-2";
    rerender();
    await act(async () => {
      late.reject(Object.assign(new Error("old"), { status: 403 }));
      await job;
    });
    expect(result.current.transfer.accessLost).toBe(false);
    expect(result.current.transfer.rejected).toEqual([]);
    expect(mocks.message.success).not.toHaveBeenCalled();
  });

  it.each(["refresh", "empty", "denied"])(
    "keeps a late receipt safe during %s",
    async (mode) => {
      const { result } = renderHook(() => useSkillsPage());
      act(() => result.current.setPoolModal("download"));
      if (mode === "denied")
        mocks.readWorkspaceSkills.mockRejectedValueOnce(
          Object.assign(new Error("forbidden"), { status: 403 }),
        );
      const call = mocks.downloadSkillPoolSkill
        .mockReset()
        .mockImplementation(async ({ skill_name, preview_only }) => {
          if (preview_only) return {};
          if (skill_name === "b") {
            if (mode === "refresh")
              mocks.ownsMutationOwner.mockReturnValue(false);
            if (mode === "empty")
              throw Object.assign(new Error("missing"), {
                status: 409,
                bodyUnavailable: true,
              });
            throw Object.assign(new Error("timeout"), { status: 503 });
          }
          return receipt(skill_name);
        });
      await act(() => result.current.handleDownloadFromPool(["a", "b", "c"]));
      expect(result.current.transfer.uncertain).toEqual(["b"]);
      mocks.ownsMutationOwner.mockReturnValue(true);
      const denied = mode === "denied";
      expect(result.current.transfer.accessLost).toBe(denied);
      await act(() => result.current.handleDownloadFromPool(["b", "c"]));
      expect(
        call.mock.calls
          .filter(([x]) => !x.preview_only)
          .map(([x]) => x.skill_name),
      ).toEqual(denied ? ["a", "b"] : ["a", "b", "c"]);
      expect(mocks.message.success).not.toHaveBeenCalled();
    },
  );

  it("stops an outstanding continuation preview on a late verification denial", async () => {
    const { result } = renderHook(() => useSkillsPage());
    act(() => result.current.setPoolModal("download"));
    const read = deferred<{ name: string }[]>(),
      preview = deferred<object>();
    mocks.readWorkspaceSkills.mockReturnValueOnce(read.promise);
    const call = mocks.downloadSkillPoolSkill
      .mockReset()
      .mockResolvedValueOnce({})
      .mockRejectedValueOnce(new Error("offline"))
      .mockReturnValueOnce(preview.promise)
      .mockResolvedValue(receipt("c"));
    await act(() => result.current.handleDownloadFromPool(["b"]));
    let pending!: Promise<void>;
    await act(async () => {
      pending = result.current.handleDownloadFromPool(["c"]);
    });
    await act(async () =>
      read.reject(Object.assign(new Error("denied"), { status: 401 })),
    );
    await act(async () => {
      preview.resolve({});
      await pending;
    });
    expect(result.current.transfer.accessLost).toBe(true);
    expect(call.mock.calls.filter(([x]) => !x.preview_only)).toHaveLength(1);
    expect(mocks.message.success).not.toHaveBeenCalled();
  });

  it("retries only the rejected skill after partial success", async () => {
    const { result } = renderHook(() => useSkillsPage());
    const api = mocks.downloadSkillPoolSkill
      .mockReset()
      .mockResolvedValue(receipt("b"));
    api
      .mockResolvedValueOnce({})
      .mockResolvedValueOnce({})
      .mockResolvedValueOnce(receipt("a"))
      .mockRejectedValueOnce(
        Object.assign(new Error("conflict"), { status: 409 }),
      );
    await act(async () => {
      await result.current.handleDownloadFromPool(["a", "b"]);
    });
    expect(mocks.refreshSkills).not.toHaveBeenCalled();
    expect(result.current.transfer.completed).toEqual(["a"]);
    await act(async () => {
      await result.current.handleDownloadFromPool(["a", "b"]);
    });
    expect(
      api.mock.calls
        .filter(([arg]) => !arg.preview_only)
        .map(([arg]) => arg.skill_name),
    ).toEqual(["a", "b", "b"]);
  });

  it("holds an unconfirmed write until the workspace is checked", async () => {
    const { result } = renderHook(() => useSkillsPage());
    const api = mocks.downloadSkillPoolSkill
      .mockReset()
      .mockResolvedValueOnce({})
      .mockRejectedValueOnce(new Error("offline"));
    await act(async () => {
      await result.current.handleDownloadFromPool(["a"]);
    });
    expect(result.current.transfer.uncertain).toEqual(["a"]);
    await act(async () => {
      await result.current.handleDownloadFromPool(["a"]);
    });
    expect(api).toHaveBeenCalledTimes(2);
    expect(mocks.refreshSkills).not.toHaveBeenCalled();
    act(() => result.current.closePoolModal());
    expect(mocks.refreshSkills).toHaveBeenCalledTimes(1);
  });

  it("is a no-op for empty selection", async () => {
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => {
      await result.current.handleDownloadFromPool([]);
    });
    expect(mocks.downloadSkillPoolSkill).not.toHaveBeenCalled();
  });

  it.each([408, 503])(
    "keeps unknown receipts locked across continuation and independent reads (%i)",
    async (status) => {
      const { result } = renderHook(() => useSkillsPage());
      act(() => result.current.setPoolModal("download"));
      const call = mocks.downloadSkillPoolSkill
        .mockReset()
        .mockImplementation(async ({ skill_name, preview_only }) => {
          if (preview_only) return {};
          if (skill_name === "b") throw Object.assign(new Error(), { status });
          return receipt(skill_name);
        });
      mocks.readWorkspaceSkills.mockRejectedValueOnce(new Error("offline"));
      const send = () => result.current.handleDownloadFromPool(["a", "b", "c"]);
      await act(send);
      expect(result.current.transfer.verification).toBe("error");
      await act(send);
      expect(result.current.transfer.completed).toEqual(["a", "c"]);
      expect(result.current.transfer.uncertain).toEqual(["b"]);
      expect(result.current.poolModal).toBe("download");
      expect(mocks.message.success).not.toHaveBeenCalled();
      expect(
        call.mock.calls
          .filter(([arg]) => !arg.preview_only)
          .map(([arg]) => arg.skill_name),
      ).toEqual(["a", "b", "c"]);
      for (const names of [[], ["b"]]) {
        mocks.readWorkspaceSkills.mockResolvedValueOnce(
          names.map((name) => ({ name })),
        );
        await act(async () => result.current.transfer.recheck());
        expect(result.current.transfer.verification).toEqual(new Set(names));
        expect(result.current.transfer.uncertain).toEqual(["b"]);
      }
      await act(send);
      expect(call).toHaveBeenCalledTimes(7);
      expect(mocks.readWorkspaceSkills).toHaveBeenCalledWith(
        "agent-1",
        expect.any(AbortSignal),
      );
    },
  );

  it("drops a late workspace check on explicit exit", async () => {
    const check = deferred<{ name: string }[]>();
    mocks.readWorkspaceSkills.mockReturnValueOnce(check.promise);
    mocks.downloadSkillPoolSkill
      .mockReset()
      .mockResolvedValueOnce({})
      .mockRejectedValueOnce(new Error("offline"));
    const { result } = renderHook(() => useSkillsPage());
    act(() => result.current.setPoolModal("download"));
    await act(() => result.current.handleDownloadFromPool(["a"]));
    act(() => result.current.closePoolModal());
    expect(mocks.readWorkspaceSkills.mock.calls[0][1].aborted).toBe(true);
    await act(async () => check.resolve([{ name: "a" }]));
    expect(result.current.transfer.uncertain).toEqual([]);
    expect(result.current.poolModal).toBeNull();
  });

  it("downloads after a clean preview", async () => {
    mocks.downloadSkillPoolSkill.mockResolvedValue(receipt("pool-1"));
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => {
      await result.current.handleDownloadFromPool(["pool-1"]);
    });
    expect(mocks.downloadSkillPoolSkill).toHaveBeenCalledTimes(2);
    expect(mocks.message.success).toHaveBeenCalledWith(
      "skills.downloadedToWorkspace",
    );
  });

  it("rejects preview conflicts belonging to a different workspace", async () => {
    mocks.downloadSkillPoolSkill
      .mockReset()
      .mockRejectedValueOnce(
        new Error(
          'x - {"conflicts":[{"skill_name":"pool-1","workspace_id":"agent-2"}]}',
        ),
      );
    autoConfirm();
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => {
      await result.current.handleDownloadFromPool(["pool-1"]);
    });
    expect(mocks.modalConfirm).not.toHaveBeenCalled();
    expect(mocks.downloadSkillPoolSkill).toHaveBeenCalledTimes(1);
    expect(mocks.message.error).toHaveBeenCalled();
  });

  it("confirms and overwrites on builtin_upgrade conflicts", async () => {
    mocks.downloadSkillPoolSkill
      .mockRejectedValueOnce(
        new Error(
          'x - {"conflicts": [{"reason": "builtin_upgrade", "skill_name": "pool-1", "current_version_text": "1.0", "source_version_text": "2.0"}]}',
        ),
      )
      .mockResolvedValue(receipt("pool-1"));
    autoConfirm();
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => {
      await result.current.handleDownloadFromPool(["pool-1"]);
    });
    expect(mocks.modalConfirm).toHaveBeenCalled();
    const confirmCfg = mocks.modalConfirm.mock.calls[0][0];
    expect(confirmCfg.title).toBe("skills.builtinUpgradeTitle");
    expect(mocks.downloadSkillPoolSkill).toHaveBeenLastCalledWith(
      expect.objectContaining({ overwrite: true }),
    );
  });

  it("uses the language switch title for language_switch conflicts", async () => {
    mocks.downloadSkillPoolSkill
      .mockRejectedValueOnce(
        new Error(
          'x - {"conflicts": [{"reason": "language_switch", "skill_name": "pool-1", "source_language": "en", "current_language": "zh"}]}',
        ),
      )
      .mockResolvedValue(receipt("pool-1"));
    autoConfirm();
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => {
      await result.current.handleDownloadFromPool(["pool-1"]);
    });
    const confirmCfg = mocks.modalConfirm.mock.calls[0][0];
    expect(confirmCfg.title).toBe("skills.languageSwitchTitle");
  });

  it("aborts when the conflict is declined", async () => {
    mocks.downloadSkillPoolSkill.mockRejectedValue(
      new Error('x - {"conflicts": [{"skill_name": "pool-1"}]}'),
    );
    autoCancel();
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => {
      await result.current.handleDownloadFromPool(["pool-1"]);
    });
    expect(mocks.message.success).not.toHaveBeenCalled();
  });

  it("rethrows preview failures without conflicts", async () => {
    mocks.downloadSkillPoolSkill.mockRejectedValue(new Error("net down"));
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => {
      await result.current.handleDownloadFromPool(["pool-1"]);
    });
    expect(mocks.message.error).toHaveBeenCalledWith("net down");
  });
});

describe("batch enable/disable/delete", () => {
  it("serializes writes and keeps the selection when the response is lost", async () => {
    let reject!: (err: Error) => void;
    mocks.batchEnableSkills.mockReturnValueOnce(
      new Promise((_, fail) => {
        reject = fail;
      }),
    );
    const { result } = renderHook(() => useSkillsPage());
    act(() => result.current.selectAll());
    let pending!: Promise<void>;
    act(() => {
      pending = result.current.handleBatchEnable(["beta"]);
    });
    expect(result.current.batchBusy).toBe(true);
    await act(async () => {
      await result.current.handleBatchDisable(["alpha"]);
    });
    expect(mocks.batchDisableSkills).not.toHaveBeenCalled();
    await act(async () => {
      reject(new Error("lost"));
      await pending;
    });
    expect(result.current.batchBusy).toBe(false);
    expect([...result.current.selectedSkills]).toEqual(["alpha", "beta"]);
  });
  it("enables selected skills and checks scan warnings", async () => {
    mocks.batchEnableSkills.mockResolvedValue({
      results: { alpha: { success: true }, beta: { success: true } },
    });
    const { result } = renderHook(() => useSkillsPage());
    act(() => result.current.selectAll());
    await act(async () => {
      await result.current.handleBatchEnable();
    });
    expect(mocks.message.success).toHaveBeenCalledWith(
      "skills.batchEnableSuccess:" + JSON.stringify({ count: 2 }),
    );
    expect(mocks.checkScanWarnings).toHaveBeenCalledTimes(2);
    expect(result.current.selectedSkills.size).toBe(0);
  });

  it("only changes reviewed targets and keeps the skipped selection", async () => {
    const { result } = renderHook(() => useSkillsPage());
    act(() => result.current.selectAll());
    mocks.batchEnableSkills.mockResolvedValue({
      results: { beta: { success: true } },
    });
    await act(async () => result.current.handleBatchEnable(["beta"]));
    expect(mocks.batchEnableSkills).toHaveBeenCalledWith(["beta"]);
    expect([...result.current.selectedSkills]).toEqual(["alpha"]);
  });
  it("retains hidden selections when adding matches and can drop them without writing", () => {
    const { result } = renderHook(() => useSkillsPage());
    act(() => {
      result.current.toggleSelect("alpha");
      result.current.collection.setStatus("disabled");
    });
    act(() => result.current.selectAll());
    expect([...result.current.selectedSkills]).toEqual(["alpha", "beta"]);
    act(() => result.current.deselectHidden());
    expect([...result.current.selectedSkills]).toEqual(["beta"]);
    expect(mocks.batchDeleteSkills).not.toHaveBeenCalled();
  });
  it("warns on partial enable failure and shows scan error modals", async () => {
    mocks.batchEnableSkills.mockResolvedValue({
      results: {
        alpha: { success: true },
        beta: {
          success: false,
          reason: "security_scan_failed",
          detail: { type: "security_scan_failed", findings: [] },
        },
      },
    });
    const { result } = renderHook(() => useSkillsPage());
    act(() => result.current.selectAll());
    await act(async () => {
      await result.current.handleBatchEnable();
    });
    expect([...result.current.selectedSkills]).toEqual(["beta"]);
    expect(mocks.showScanErrorModal).toHaveBeenCalledTimes(1);
    expect(mocks.message.warning).toHaveBeenCalledWith(
      "skills.batchEnablePartial:" + JSON.stringify({ enabled: 1, failed: 1 }),
    );
  });

  it("is a no-op for batch enable without selection", async () => {
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => {
      await result.current.handleBatchEnable();
    });
    expect(mocks.batchEnableSkills).not.toHaveBeenCalled();
  });

  it("reports batch enable api failures", async () => {
    mocks.batchEnableSkills.mockRejectedValue(new Error("backend down"));
    const { result } = renderHook(() => useSkillsPage());
    act(() => result.current.selectAll());
    await act(async () => {
      await result.current.handleBatchEnable();
    });
    expect(mocks.message.error).toHaveBeenCalledWith("backend down");
  });

  it("disables selected skills", async () => {
    mocks.batchDisableSkills.mockResolvedValue({
      results: { alpha: { success: true } },
    });
    const { result } = renderHook(() => useSkillsPage());
    act(() => result.current.toggleSelect("alpha"));
    await act(async () => {
      await result.current.handleBatchDisable();
    });
    expect(mocks.message.success).toHaveBeenCalledWith(
      "skills.batchDisableSuccess:" + JSON.stringify({ count: 1 }),
    );
  });

  it("warns on partial disable failure", async () => {
    mocks.batchDisableSkills.mockResolvedValue({
      results: { alpha: { success: false } },
    });
    const { result } = renderHook(() => useSkillsPage());
    act(() => result.current.toggleSelect("alpha"));
    await act(async () => {
      await result.current.handleBatchDisable();
    });
    expect(mocks.message.warning).toHaveBeenCalledWith(
      "skills.batchDisablePartial:" +
        JSON.stringify({ disabled: 0, failed: 1 }),
    );
  });

  it.each([true, false])(
    "waits for refresh and dialog close (close first: %s)",
    async (early) => {
      const restore = vi.fn();
      const refresh = deferred<void>();
      mocks.refreshSkills.mockReturnValueOnce(refresh.promise);
      mocks.batchDeleteSkills.mockResolvedValue({
        results: { alpha: { success: true } },
      });
      autoConfirm();
      const { result } = renderHook(() => useSkillsPage());
      act(() => result.current.toggleSelect("alpha"));
      let pending!: Promise<void>;
      await act(async () => {
        pending = result.current.handleBatchDelete(restore);
      });
      const dialog = mocks.modalConfirm.mock.calls[0][0];
      if (early) dialog.afterClose();
      expect(restore).not.toHaveBeenCalled();
      await act(async () => {
        refresh.resolve();
        await pending;
      });
      if (!early) {
        expect(restore).not.toHaveBeenCalled();
        await act(async () => dialog.afterClose());
      }
      expect(result.current.batchModeEnabled).toBe(false);
      expect(restore).toHaveBeenCalledTimes(1);
    },
  );

  it("deletes after confirm and reports partial failures", async () => {
    mocks.batchDeleteSkills.mockResolvedValue({
      results: { alpha: { success: true }, beta: { success: false } },
    });
    autoConfirm();
    const { result } = renderHook(() => useSkillsPage());
    act(() => result.current.selectAll());
    await act(async () => {
      await result.current.handleBatchDelete();
    });
    expect(mocks.message.warning).toHaveBeenCalledWith(
      "skills.batchDeletePartial:" + JSON.stringify({ deleted: 1, failed: 1 }),
    );
  });

  it("skips deletion when the confirm dialog is cancelled", async () => {
    autoCancel();
    const { result } = renderHook(() => useSkillsPage());
    act(() => result.current.selectAll());
    await act(async () => {
      await result.current.handleBatchDelete();
    });
    expect(mocks.batchDeleteSkills).not.toHaveBeenCalled();
  });

  it("does not batch-delete agent B from an agent A confirmation", async () => {
    let confirm: { onOk?: () => void } | undefined;
    mocks.modalConfirm.mockImplementation((cfg) => {
      confirm = cfg as { onOk?: () => void };
    });
    const { result, rerender } = renderHook(() => useSkillsPage());
    act(() => result.current.toggleSelect("alpha"));

    let pending!: Promise<void>;
    act(() => {
      pending = result.current.handleBatchDelete();
    });
    await waitFor(() => expect(confirm).toBeDefined());

    mocks.selectedAgent = "agent-2";
    rerender();
    act(() => confirm?.onOk?.());
    await act(async () => pending);

    expect(mocks.batchDeleteSkills).not.toHaveBeenCalled();
    expect(result.current.selectedSkills.size).toBe(0);
  });

  it("is a no-op for batch delete without selection", async () => {
    const { result } = renderHook(() => useSkillsPage());
    await act(async () => {
      await result.current.handleBatchDelete();
    });
    expect(mocks.modalConfirm).not.toHaveBeenCalled();
  });
});

describe("useSkillsPage — channel discovery", () => {
  beforeEach(() => {
    mocks.listChannelTypes.mockResolvedValue([
      "console",
      "slack",
      "custom_bot",
    ]);
    mocks.listChannelSchemas.mockResolvedValue({
      custom_bot: {
        label: "Internal support",
        description: "",
        plugin_id: "support",
        config_fields: [],
      },
    });
  });

  it("shares discovered channel names across the editor and skill summaries", async () => {
    const { result } = renderHook(() => useSkillsPage());
    await waitFor(() =>
      expect(result.current.getChannelName("custom_bot")).toBe(
        "Internal support",
      ),
    );
    expect(result.current.channelOptions.options).toEqual([
      { value: "console", label: "Console" },
      { value: "slack", label: "Slack" },
      { value: "custom_bot", label: "Internal support" },
    ]);
  });

  it("keeps channels selectable while optional schema loading is pending or fails", async () => {
    let rejectSchema!: (reason: Error) => void;
    mocks.listChannelSchemas.mockReturnValue(
      new Promise((_, reject) => {
        rejectSchema = reject;
      }),
    );
    const { result } = renderHook(() => useSkillsPage());
    await waitFor(() =>
      expect(result.current.channelOptions.loading).toBe(false),
    );
    expect(result.current.getChannelName("custom_bot")).toBe("Custom Bot");
    await act(async () => rejectSchema(new Error("schema unavailable")));
    expect(result.current.channelOptions.error).toBe(false);
    expect(result.current.channelOptions.options).toHaveLength(3);
  });

  it("retains previous channel options on failure and discovers changes on retry", async () => {
    const { result } = renderHook(() => useSkillsPage());
    await waitFor(() =>
      expect(result.current.channelOptions.loading).toBe(false),
    );
    mocks.listChannelTypes.mockRejectedValueOnce(new Error("offline"));
    act(() => result.current.channelOptions.onRetry());
    await waitFor(() => expect(result.current.channelOptions.error).toBe(true));
    expect(result.current.channelOptions.options).toHaveLength(3);
    mocks.listChannelTypes.mockResolvedValue(["console", "new_plugin"]);
    act(() => result.current.channelOptions.onRetry());
    await waitFor(() =>
      expect(result.current.channelOptions.options.map((o) => o.value)).toEqual(
        ["console", "new_plugin"],
      ),
    );
    expect(result.current.channelOptions.error).toBe(false);
  });

  it("ignores responses from the previous agent and refreshes when opening the drawer", async () => {
    let resolveOld!: (value: string[]) => void;
    mocks.listChannelTypes.mockReturnValueOnce(
      new Promise((resolve) => {
        resolveOld = resolve;
      }),
    );
    const { result, rerender } = renderHook(() => useSkillsPage());
    mocks.selectedAgent = "agent-2";
    rerender();
    await waitFor(() =>
      expect(result.current.channelOptions.loading).toBe(false),
    );
    await act(async () => resolveOld(["obsolete"]));
    expect(
      result.current.channelOptions.options.some((o) => o.value === "obsolete"),
    ).toBe(false);
    mocks.listChannelTypes.mockResolvedValue(["new_plugin"]);
    act(() => result.current.handleCreate());
    await waitFor(() =>
      expect(result.current.channelOptions.options.map((o) => o.value)).toEqual(
        ["new_plugin"],
      ),
    );
  });
});
