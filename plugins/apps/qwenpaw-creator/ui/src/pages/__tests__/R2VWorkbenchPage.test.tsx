import { cloneProject, seedProject } from "@/test/projectSnapshotFixtures";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it } from "vitest";
import R2VWorkbenchPage from "@/pages/R2VWorkbenchPage";
import PlanPage from "@/pages/PlanPage";
import { NavigationRuntime } from "@/routing/navigation";
import { useAgentDockUiStore } from "@/store/agentDockUiStore";
import { useCreatorInteractionStore } from "@/store/creatorInteractionStore";
import { useWorkGraphStore } from "@/store/workGraphStore";
import { useCreatorTaskViewStore } from "@/store/creatorTaskViewStore";
import { useProjectSnapshotStore } from "@/store/projectSnapshotStore";
import { projectDocument } from "@/test/creatorFixtures";
import { installMockFetch } from "@/test/mockFetch";
import type { ProjectDocument } from "@/contracts/creator";
import type { WorkGraphNode } from "@/contracts/creator/workGraph";

const mediaBudget = { mediaCallBudget: 20 };

function withSecondVideoVersion(project = cloneProject()): ProjectDocument {
  project.assets.files_by_id["file:r2v-video2"] = {
    file_id: "file:r2v-video2",
    kind: "artifact",
    relative_uri: "artifacts/window-2.mp4",
    sha256: "sha-r2v-2",
    size_bytes: 2048,
    media_type: "video/mp4",
    created_at: "2026-07-20T00:01:30Z",
  };
  project.assets.artifact_versions_by_id["r2v-window-v2"] = {
    ...project.assets.artifact_versions_by_id["r2v-window-v1"],
    version_id: "r2v-window-v2",
    name: "午饭名场面视频 v2",
    file_id: "file:r2v-video2",
    checksum: "sha-r2v-2",
    created_at: "2026-07-20T00:01:30Z",
  };
  project.assets.artifact_slots_by_id[
    "element:r2v-window:video"
  ].version_ids.push("r2v-window-v2");
  return project;
}

function modelRoutes(model: string): Parameters<typeof installMockFetch>[0] {
  return [
    {
      match: "/projects/p1/tasks",
      method: "GET",
      response: { json: { items: [] } },
    },
    {
      match: "/specialist-runs",
      method: "GET",
      response: { json: { items: [] } },
    },
    {
      match: "/work-graph",
      method: "GET",
      response: {
        json: {
          projectId: "p1",
          generation: 3,
          counts: {},
          nodes: [],
          mediaCalls: 0,
          ...mediaBudget,
        },
      },
    },
    {
      match: "/projects/p1/project",
      method: "GET",
      response: {
        get json() {
          const current = useProjectSnapshotStore.getState();
          return {
            projectId: "p1",
            generation: current.generation,
            etag: current.etag,
            syncStatus: "healthy",
            project: current.project,
          };
        },
      },
    },
    {
      match: "/prompt-sync?stage=",
      method: "GET",
      response: {
        json: {
          status: "current",
          baselineToken: "verified-current",
          narrative: (
            projectDocument.timelines.items["timeline:main"].elements_by_id[
              "r2v-window"
            ].creation as { narrative: string }
          ).narrative,
          changedSources: [],
          suggestedSource: null,
          storyboardPrompt: "暖色餐厅窗外的橘猫",
          videoPrompt: "镜头缓慢推近，橘猫眨眼",
        },
      },
    },
    {
      match: "/models/resolved",
      response: { json: { video: { provider: "wan", model } } },
    },
  ];
}

/** PATCH endpoint answering with the given next-generation Project. */
function patchRoutes(updated: ProjectDocument) {
  updated.generation = 4;
  const { calls } = installMockFetch([
    ...modelRoutes("wan2.7-r2v"),
    {
      match: "/projects/p1/project",
      method: "PATCH",
      response: {
        json: {
          projectId: "p1",
          generation: 4,
          etag: '"sha256:g4"',
          changedPointers: [],
          project: updated,
        },
      },
    },
  ]);
  return calls;
}

async function expectPatch(
  calls: ReturnType<typeof installMockFetch>["calls"],
  path: string,
  value: string,
) {
  await waitFor(() =>
    expect(calls.some((call) => call.method === "PATCH")).toBe(true),
  );
  expect(calls.find((call) => call.method === "PATCH")!.body).toMatchObject({
    operations: [{ op: "replace", path, value }],
  });
}

function renderWorkbench(entry = "/project/p1/plan/element/r2v-window") {
  return render(
    <MemoryRouter initialEntries={[entry]}>
      <NavigationRuntime />
      <Routes>
        <Route path="/project/:id/plan" element={<PlanPage />} />
        <Route
          path="/project/:id/plan/element/:elementId"
          element={<R2VWorkbenchPage />}
        />
      </Routes>
    </MemoryRouter>,
  );
}

/** A work-graph node for ``element:r2v-window`` with the sync gate set. */
function syncNode(
  kind: "storyboard" | "video",
  promptSyncRequired: boolean,
): WorkGraphNode {
  return {
    id: `${kind}:r2v-window`,
    kind,
    label: kind,
    status: promptSyncRequired ? "gated" : "ready",
    deps: [],
    lane: "main",
    taskId: null,
    progress: null,
    error: null,
    missing: promptSyncRequired ? ["分镜内容与提示词待同步"] : [],
    locator: {},
    dispatchable: false,
    promptSyncRequired,
  };
}

/**
 * Seed the work-graph store the page reads ``promptSyncRequired`` from. The
 * workbench never refreshes the graph itself (only the agent dock's
 * WorkGraphPanel does), so this state is exactly what the render sees.
 */
function seedWorkGraph(...nodes: WorkGraphNode[]) {
  useWorkGraphStore.setState({
    projectId: "p1",
    graph: {
      projectId: "p1",
      generation: 1,
      counts: {},
      mediaCalls: 0,
      ...mediaBudget,
      nodes,
    },
  });
}

describe("R2V Workbench page", () => {
  beforeEach(() => {
    useProjectSnapshotStore.getState().reset();
    useCreatorTaskViewStore.getState().reset();
    useWorkGraphStore.getState().reset();
    useCreatorInteractionStore.getState().reset();
    useAgentDockUiStore.getState().reset();
    seedProject();
    // Default resolved-models mock so rendering never issues a real call.
    installMockFetch(modelRoutes("wan2.7-r2v"));
  });

  it("renders the origin/main workbench surfaces for an R2V Element", () => {
    const { container } = renderWorkbench();

    expect(
      screen.getByText(/视频方案 \/ 午饭名场面 \/ 制作工作台/),
    ).toBeInTheDocument();
    // No generation_mode in the legacy fixture → historical r2v default.
    expect(
      container.querySelector('[data-generation-mode="r2v"]'),
    ).toHaveTextContent("参考生视频");
    expect(screen.queryByDisplayValue("橘猫隔窗看向午饭")).toBeNull();
    expect(
      container.querySelector('[data-artifact-version="r2v-window-v1"]'),
    ).toBeInTheDocument();
    expect(container.querySelector("video")).toHaveAttribute(
      "src",
      "/api/qwenpaw-creator/media/artifacts/r2v-window-v1",
    );
    // 设计 84:38986 右栏只保留生成结果与元信息：引用素材/资产绑定不再渲染。
    expect(screen.queryByText(/引用素材/)).toBeNull();
    expect(screen.queryByText("资产绑定")).toBeNull();
    expect(useCreatorInteractionStore.getState().selectedRef).toBe(
      "element:r2v-window",
    );
  });

  it("regenerates the storyboard node directly with no choice dialog", async () => {
    // Regeneration is node-scoped now: the click re-renders only this stage
    // from current content — no keep-vs-rewrite dialog, no AI proposal.
    const { calls } = installMockFetch([
      ...modelRoutes("wan2.7-r2v"),
      { match: "/specialist-runs", response: { json: { items: [] } } },
      { match: "/projects/p1/tasks", response: { json: { items: [] } } },
      {
        match: "/work-graph/nodes/storyboard%3Ar2v-window/dispatch",
        method: "POST",
        response: {
          json: { ok: true, nodeId: "storyboard:r2v-window", dispatched: true },
        },
      },
    ]);
    const { container } = renderWorkbench();
    fireEvent.click(
      container.querySelector(
        '[data-prompt-regenerate="element:r2v-window/creation/storyboard_prompt"]',
      )!,
    );
    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === "POST" &&
            call.url.includes(
              "/work-graph/nodes/storyboard%3Ar2v-window/dispatch",
            ),
        ),
      ).toBe(true),
    );
    expect(screen.queryByText("保留当前内容并生成")).toBeNull();
    expect(screen.queryByText("全部重新生成")).toBeNull();
    expect(calls.some((call) => call.url.includes("/prompt-proposals"))).toBe(
      false,
    );
  });

  it("marks the video pending regeneration when its node goes stale", async () => {
    // A manual storyboard re-render leaves the downstream video stale instead
    // of cascading; the video card surfaces it as a pending-regeneration hint.
    seedWorkGraph(syncNode("storyboard", false), {
      ...syncNode("video", false),
      status: "stale",
    });
    const { container } = renderWorkbench();
    fireEvent.click(container.querySelector('[data-stage-tab="vd"]')!);
    expect(
      await screen.findByText("分镜图已更新，视频待重新生成"),
    ).toBeInTheDocument();
  });

  it("offers the script-sync entry beside a stale hint while the script node is stale", async () => {
    // Field-report dead end: the stale-result hint carried no button, the
    // regeneration click was rejected by the stale script dependency, and
    // the only sync entry lives in the blueprint script panel.
    const project = cloneProject();
    project.assets.artifact_versions_by_id["r2v-window-v1"].stale = true;
    seedProject(project);
    const scriptNode: WorkGraphNode = {
      id: "script:timeline:main",
      kind: "script",
      label: "剧本",
      status: "stale",
      deps: [],
      lane: "main",
      taskId: null,
      progress: null,
      error: null,
      missing: [],
      locator: {},
      dispatchable: false,
    };
    seedWorkGraph(syncNode("storyboard", false), scriptNode);
    const { container } = renderWorkbench();
    fireEvent.click(container.querySelector('[data-stage-tab="vd"]')!);

    const hint = await screen.findByText("该结果基于旧版方案，需要重新生成。");
    expect(
      hint.parentElement?.querySelector("[data-stale-script-sync]"),
    ).toHaveTextContent("去更新剧本");
  });

  it("surfaces the prompt-sync gate and clears it through the explicit confirm button", async () => {
    // Problem 4 (deadlock): the workbench used to show no sync state at all
    // and only the later regenerate call was rejected. The gate must be
    // visible here with a button that re-stamps the baseline in place.
    let storyboardStatus: "needs_update" | "current" = "needs_update";
    const { calls } = installMockFetch([
      ...modelRoutes("wan2.7-r2v").filter(
        (route) => route.match !== "/prompt-sync?stage=",
      ),
      {
        match: "/prompt-sync?stage=storyboard",
        method: "GET",
        response: {
          get json() {
            return {
              status: storyboardStatus,
              baselineToken: "baseline-gate",
              narrative: (
                projectDocument.timelines.items["timeline:main"].elements_by_id[
                  "r2v-window"
                ].creation as { narrative: string }
              ).narrative,
              changedSources: [],
              suggestedSource: null,
              storyboardPrompt: "暖色餐厅窗外的橘猫",
              videoPrompt: "镜头缓慢推近，橘猫眨眼",
            };
          },
        },
      },
      {
        match: "/prompt-sync?stage=video",
        method: "GET",
        response: {
          json: {
            status: "current",
            baselineToken: "verified-current",
            narrative: "",
            changedSources: [],
            suggestedSource: null,
            storyboardPrompt: "",
            videoPrompt: "",
          },
        },
      },
      {
        match: "/prompt-sync/confirm?stage=storyboard",
        method: "POST",
        response: {
          get json() {
            storyboardStatus = "current";
            return { status: "current" };
          },
        },
      },
    ]);
    const { container } = renderWorkbench();

    const banner = await waitFor(() => {
      const node = container.querySelector(
        '[data-prompt-sync-gate="storyboard"]',
      );
      expect(node).not.toBeNull();
      return node!;
    });
    expect(banner).toHaveTextContent(
      "剧本已更新，这组提示词需要重新同步后才能继续生成。",
    );

    fireEvent.click(
      container.querySelector('[data-prompt-sync-confirm="storyboard"]')!,
    );
    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === "POST" &&
            call.url.endsWith("/prompt-sync/confirm?stage=storyboard"),
        ),
      ).toBe(true),
    );
    await waitFor(() =>
      expect(
        container.querySelector('[data-prompt-sync-gate="storyboard"]'),
      ).toBeNull(),
    );
    expect(
      await screen.findByText("提示词已同步，可以继续生成。"),
    ).toBeInTheDocument();
  });

  it("round-trips between the Plan detail CTA and the workbench", async () => {
    renderWorkbench("/project/p1/plan?element=r2v-window");

    fireEvent.click(screen.getByRole("button", { name: /去制作台编辑/ }));
    // 制作台以工作区整页视图打开（片段编辑层设计，不再跳转独立路由）。
    await waitFor(() =>
      expect(
        screen.getByText(/视频方案 \/ 午饭名场面 \/ 制作工作台/),
      ).toBeInTheDocument(),
    );
    expect(
      document.querySelector("[data-workbench-modal='r2v-window']"),
    ).toBeInTheDocument();

    // 整页制作台通过页头「返回视频方案」箭头关闭。
    fireEvent.click(screen.getByRole("button", { name: "返回视频方案" }));
    await waitFor(() =>
      expect(
        document.querySelector("[data-workbench-modal='r2v-window']"),
      ).not.toBeInTheDocument(),
    );
    // The creative brief moved to the blueprint page; episode switching
    // lives in the workspace sidebar, so the plan page greets with the
    // timeline-title heading.
    expect(
      screen.getByRole("heading", { name: "第1集 · 晨光出发" }),
    ).toBeInTheDocument();
    // Prompt 编辑已迁往制作台；详情回落为关键信息总览。
    expect(screen.getByText("创作意图")).toBeInTheDocument();
  });

  it("keeps non-R2V Elements out of the workbench with a way back", () => {
    renderWorkbench("/project/p1/plan/element/edit-opening");

    expect(
      screen.getByText("该时间线内容不是 AI 生成画面，没有独立工作台"),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "返回方案" }),
    ).toBeInTheDocument();
  });

  it.each<[string, string, string, string]>([
    [
      "prompt",
      "镜头缓慢推近，橘猫眨眼",
      "镜头快速拉远",
      "/timelines/items/timeline:main/elements_by_id/r2v-window/creation/video_prompt",
    ],
    [
      "storyboard prompt",
      "暖色餐厅窗外的橘猫",
      "橘猫扒着窗台",
      "/timelines/items/timeline:main/elements_by_id/r2v-window/creation/storyboard_prompt",
    ],
  ])(
    "auto-saves %s edits through the Project CAS Patch endpoint on blur",
    async (_field, current, next, path) => {
      const calls = patchRoutes(cloneProject());
      renderWorkbench();

      const input = screen.getByDisplayValue(current);
      fireEvent.change(input, { target: { value: next } });
      // Typing alone never commits; leaving the field is the save boundary.
      expect(calls.some((call) => call.method === "PATCH")).toBe(false);
      fireEvent.blur(input);
      await expectPatch(calls, path, next);
    },
  );

  it("keeps production reference diagnostics quiet and reports manual save failures", async () => {
    const project = cloneProject();
    const creation =
      project.timelines.items["timeline:main"].elements_by_id["r2v-window"]
        .creation;
    if (creation.type !== "r2v") throw new Error("Expected R2V fixture");
    creation.storyboard_prompt = "[Image 3] 中的橘猫扒着窗台";
    seedProject(project);
    const saveError = "参考图片编号超出了当前参考图列表，请修正后保存。";
    const { calls } = installMockFetch([
      ...modelRoutes("wan2.7-r2v"),
      {
        match: "/r2v-references",
        response: {
          json: {
            elementId: "r2v-window",
            stage: "storyboard",
            storyboardSelected: false,
            ready: false,
            invalidMarkerIndices: [3],
            references: [],
          },
        },
      },
      {
        match: "/projects/p1/project",
        method: "PATCH",
        response: { status: 422, ok: false, json: { message: saveError } },
      },
    ]);
    const { container } = renderWorkbench();
    const regenerate = container.querySelector(
      '[data-prompt-regenerate="element:r2v-window/creation/storyboard_prompt"]',
    );
    await waitFor(() => expect(regenerate).toBeDisabled());
    expect(
      screen.queryByText(/参考图缺失、数量超限或引用编号不匹配/),
    ).toBeNull();
    expect(
      container.querySelector('[data-prompt-token-missing="3"]'),
    ).toHaveTextContent("IMG 3");
    expect(screen.queryByText(/未绑定/)).toBeNull();
    expect(screen.queryByText(saveError, { exact: false })).toBeNull();
    expect(calls.some((call) => call.method === "PATCH")).toBe(false);

    const input = screen.getByDisplayValue(creation.storyboard_prompt);
    fireEvent.change(input, {
      target: { value: "[Image 8] 中的橘猫扒着窗台" },
    });
    expect(screen.queryByText(saveError, { exact: false })).toBeNull();
    fireEvent.blur(input);
    expect(
      await screen.findByText(saveError, { exact: false }),
    ).toBeInTheDocument();
    fireEvent.change(input, { target: { value: creation.storyboard_prompt } });
  });

  it("dispatches the video node from the prompt-card regenerate button", async () => {
    const { calls } = installMockFetch([
      ...modelRoutes("wan2.7-r2v"),
      { match: "/specialist-runs", response: { json: { items: [] } } },
      { match: "/projects/p1/tasks", response: { json: { items: [] } } },
      {
        match: "/work-graph/nodes/video%3Ar2v-window/dispatch",
        method: "POST",
        response: {
          json: { ok: true, nodeId: "video:r2v-window", dispatched: true },
        },
      },
    ]);
    const { container } = renderWorkbench();

    fireEvent.click(container.querySelector('[data-stage-tab="vd"]')!);
    fireEvent.click(
      container.querySelector(
        '[data-prompt-regenerate="element:r2v-window/creation/video_prompt"]',
      )!,
    );
    // Node-scoped: the regenerate click dispatches this node directly.
    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === "POST" &&
            call.url.includes("/work-graph/nodes/video%3Ar2v-window/dispatch"),
        ),
      ).toBe(true),
    );
    // Clean draft: regenerate must not fire a project PATCH.
    expect(calls.some((call) => call.method === "PATCH")).toBe(false);
    expect(
      calls.some((call) => call.url.endsWith("/prompt-sync?stage=video")),
    ).toBe(true);
    expect(calls.some((call) => call.url.includes("/prompt-proposals"))).toBe(
      false,
    );
  });

  it("applies a dirty prompt draft before dispatching regeneration", async () => {
    const updated = cloneProject();
    updated.generation = 4;
    const { calls } = installMockFetch([
      ...modelRoutes("wan2.7-r2v"),
      { match: "/specialist-runs", response: { json: { items: [] } } },
      { match: "/projects/p1/tasks", response: { json: { items: [] } } },
      {
        match: "/projects/p1/project",
        method: "PATCH",
        response: {
          json: {
            projectId: "p1",
            generation: 4,
            etag: '"sha256:g4"',
            changedPointers: [],
            project: updated,
          },
        },
      },
      {
        match: "/work-graph/nodes/storyboard%3Ar2v-window/dispatch",
        method: "POST",
        response: {
          json: { ok: true, nodeId: "storyboard:r2v-window", dispatched: true },
        },
      },
    ]);
    const { container } = renderWorkbench();

    const sbPanel = container.querySelector('[data-stage-panel="sb"]')!;
    fireEvent.change(sbPanel.querySelector("textarea")!, {
      target: { value: "新的分镜 Prompt" },
    });
    fireEvent.click(
      container.querySelector(
        '[data-prompt-regenerate="element:r2v-window/creation/storyboard_prompt"]',
      )!,
    );
    // Node-scoped: the click applies the dirty draft then re-renders directly.
    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === "POST" &&
            call.url.includes(
              "/work-graph/nodes/storyboard%3Ar2v-window/dispatch",
            ),
        ),
      ).toBe(true),
    );
    // The new prompt must be persisted before the node is dispatched.
    const patchIndex = calls.findIndex((call) => call.method === "PATCH");
    const dispatchIndex = calls.findIndex(
      (call) => call.method === "POST" && call.url.includes("/dispatch"),
    );
    expect(patchIndex).toBeGreaterThanOrEqual(0);
    expect(patchIndex).toBeLessThan(dispatchIndex);
    expect(
      calls.some((call) => call.url.endsWith("/prompt-sync?stage=storyboard")),
    ).toBe(true);
    expect(calls[patchIndex].body).toMatchObject({
      operations: [
        {
          op: "replace",
          path: "/timelines/items/timeline:main/elements_by_id/r2v-window/creation/storyboard_prompt",
          value: "新的分镜 Prompt",
        },
      ],
    });
  });

  it("switches the current video version through a slot selection patch", async () => {
    seedProject(withSecondVideoVersion());
    const updated = withSecondVideoVersion();
    updated.assets.artifact_slots_by_id[
      "element:r2v-window:video"
    ].selected_version_id = "r2v-window-v2";
    const calls = patchRoutes(updated);
    const { container } = renderWorkbench();

    fireEvent.click(
      container.querySelector('[data-artifact-version="r2v-window-v2"]')!,
    );
    expect(container.querySelector("video")).toHaveAttribute(
      "src",
      "/api/qwenpaw-creator/media/artifacts/r2v-window-v2",
    );
    fireEvent.click(screen.getByRole("button", { name: "设为当前" }));
    await expectPatch(
      calls,
      "/assets/artifact_slots_by_id/element:r2v-window:video/selected_version_id",
      "r2v-window-v2",
    );
  });

  it("keeps the right rail to result and meta per the segment-editor design", async () => {
    installMockFetch([
      {
        match: "/models/resolved",
        response: {
          json: { video: { provider: "wan", model: "wan2.7-r2v" } },
        },
      },
      {
        match: "/r2v-references",
        response: {
          json: {
            elementId: "r2v-window",
            storyboardSelected: true,
            references: [
              {
                index: 1,
                versionId: "sb-window-v1",
                kind: "storyboard",
                name: "分镜图",
              },
              {
                index: 2,
                versionId: "cat-video-v1",
                kind: "source",
                name: "橘猫原始视频",
              },
            ],
          },
        },
      },
    ]);
    // 绑定一个还没生成设计图的道具：卡片必须以虚线占位形态出现。
    const project = cloneProject();
    project.visual.entities.order.push("lantern");
    project.visual.entities.items["lantern"] = {
      entity_id: "lantern",
      kind: "prop",
      name: "旧灯笼",
      description: "",
      continuity: "",
      required_variant_ids: [],
      variants: { order: [], items: {} },
      selected_artifact_version_id: null,
    };
    const r2vDraft =
      project.timelines.items["timeline:main"].elements_by_id["r2v-window"];
    if (r2vDraft.creation.type === "r2v")
      r2vDraft.creation.prop_refs = ["lantern"];
    seedProject(project);
    const { container } = renderWorkbench();

    // 右栏 = 生成结果 + 相关资产分组；阶段状态不再展示，旧的
    // 引用素材列表/资产绑定下拉也不回归（权威 [Image N] 只服务 prompt 胶囊）。
    expect(await screen.findByText("相关资产")).toBeInTheDocument();
    expect(screen.getByText("视频生成结果")).toBeInTheDocument();
    expect(screen.getByText("分镜图生成结果")).toBeInTheDocument();
    expect(screen.queryByText("阶段状态")).toBeNull();
    expect(screen.queryByText(/引用素材/)).toBeNull();
    expect(screen.queryByText("资产绑定")).toBeNull();
    // 添加入口只有标题行一个 +；空分类（场景/素材）不渲染分组。
    expect(container.querySelectorAll("[data-add-asset]")).toHaveLength(1);
    expect(container.querySelectorAll("[data-add-entity]")).toHaveLength(0);
    const rail = container.querySelector("[data-r2v-workbench] aside")!;
    expect(rail.textContent).not.toContain("场景");
    expect(rail.textContent).not.toContain("素材");
    // 已绑定的橘猫与灯笼卡可移除；未生成的灯笼是虚线占位卡（渲染「未生成」），
    // 已生成的卡不再标注「设计已完成」。
    expect(screen.getByText("圆润大橘猫")).toBeInTheDocument();
    expect(screen.getAllByLabelText("移除引用")).toHaveLength(2);
    expect(screen.getByText("旧灯笼")).toBeInTheDocument();
    expect(screen.getByText("未生成")).toBeInTheDocument();
    expect(screen.queryByText("设计已完成")).toBeNull();
    // 提示词卡固定引用预览（无原文切换），编辑胶囊在重新生成左侧。
    expect(screen.queryByText("编辑原文")).toBeNull();
    expect(screen.queryByText("引用预览")).toBeNull();
    const editPill = container.querySelector(
      '[data-prompt-edit="element:r2v-window/creation/storyboard_prompt"]',
    )!;
    expect(editPill.nextElementSibling).toHaveAttribute(
      "data-prompt-regenerate",
      "element:r2v-window/creation/storyboard_prompt",
    );
    expect(
      container.querySelectorAll(
        "[data-r2v-workbench] aside [role='combobox']",
      ),
    ).toHaveLength(0);
  });

  it.each(["startup404", "server", "network", "timeout"])(
    "recovers reference images after %s without an edit",
    async (failure) => {
      let ready = false;
      const { calls } = installMockFetch([
        ...modelRoutes("wan3.0-video-prime"),
        {
          match: "/r2v-references",
          response: {
            get ok() {
              if (!ready && failure === "network")
                throw new TypeError("offline");
              if (!ready && failure === "timeout")
                throw new DOMException("timed out", "AbortError");
              return ready;
            },
            get status() {
              return ready ? 200 : failure === "server" ? 503 : 404;
            },
            get json() {
              return ready
                ? {
                    elementId: "r2v-window",
                    stage: "storyboard",
                    storyboardSelected: true,
                    references: [
                      {
                        index: 1,
                        versionId: "cat-anchor-v1",
                        kind: "artifact",
                        name: "已恢复分镜引用",
                        available: true,
                      },
                    ],
                  }
                : { detail: "Not Found" };
            },
          },
        },
      ]);
      const project = cloneProject();
      const creation =
        project.timelines.items["timeline:main"].elements_by_id["r2v-window"]
          .creation;
      if (creation.type === "r2v") {
        creation.storyboard_prompt = "[Image 1] 保持已有角色身份";
        creation.video_prompt = "[Image 1] 保持已有角色身份";
      }
      seedProject(project);
      const { container } = renderWorkbench();
      await waitFor(() =>
        expect(
          calls.filter((call) => call.url.includes("/r2v-references")),
        ).toHaveLength(2),
      );
      ready = true;
      await waitFor(
        () =>
          expect(
            calls.filter((call) => call.url.includes("/r2v-references")),
          ).toHaveLength(4),
        { timeout: 3000 },
      );
      await waitFor(
        () =>
          expect(
            container.querySelector('[data-prompt-token="1"]'),
          ).toHaveTextContent("已恢复分镜引用"),
        { timeout: 3000 },
      );
      expect(useProjectSnapshotStore.getState().generation).toBe(
        project.generation,
      );
      expect(calls.some((call) => call.method === "PATCH")).toBe(false);
    },
  );

  it("adds assets through the thumbnail asset picker", async () => {
    const calls = patchRoutes(cloneProject());
    const { container } = renderWorkbench();

    // 单一 + 打开缩略版资产库：分类筛选 + 已绑定项预选中。
    fireEvent.click(container.querySelector("[data-add-asset]")!);
    expect(await screen.findByText("添加相关资产")).toBeInTheDocument();
    expect(
      document.querySelector('[data-picker-asset="cat"]'),
    ).toBeInTheDocument();
    // 未做任何更改的确认必须是零改动：不产生 PATCH（顺序也不得被重排）。
    fireEvent.click(document.querySelector("[data-picker-confirm]")!);
    expect(calls.some((call) => call.method === "PATCH")).toBe(false);

    // 点选素材候选（橘猫原始视频）并确认 → 一次性静默落盘。
    fireEvent.click(container.querySelector('[data-stage-tab="vd"]')!);
    fireEvent.click(container.querySelector("[data-add-asset]")!);
    fireEvent.click(
      document.querySelector('[data-picker-asset="cat-video-v1"]')!,
    );
    fireEvent.click(document.querySelector("[data-picker-confirm]")!);
    await waitFor(() =>
      expect(calls.some((call) => call.method === "PATCH")).toBe(true),
    );
    const operations = (
      calls.find((call) => call.method === "PATCH")!.body as {
        operations: Array<{ path: string; value?: unknown }>;
      }
    ).operations;
    expect(
      operations.some(
        (op) =>
          op.path ===
            "/timelines/items/timeline:main/elements_by_id/r2v-window/creation/video_reference_version_ids" &&
          Array.isArray(op.value) &&
          (op.value as string[]).includes("cat-video-v1"),
      ),
    ).toBe(true);
  });

  it("removes a bound character from the rail and persists via CAS patch", async () => {
    const updated = cloneProject();
    const r2vElement =
      updated.timelines.items["timeline:main"].elements_by_id["r2v-window"];
    if (r2vElement.creation.type === "r2v") {
      r2vElement.creation.character_refs = [];
      r2vElement.creation.visual_variant_refs = {};
    }
    const calls = patchRoutes(updated);
    renderWorkbench();

    // 移除引用是离散动作 = 语义边界：点击后草稿直接静默落盘。
    fireEvent.click(screen.getByLabelText("移除引用"));
    await waitFor(() =>
      expect(calls.some((call) => call.method === "PATCH")).toBe(true),
    );
    const operations = (
      calls.find((call) => call.method === "PATCH")!.body as {
        operations: Array<{ path: string; value?: unknown }>;
      }
    ).operations;
    expect(
      operations.some(
        (op) =>
          op.path ===
            "/timelines/items/timeline:main/elements_by_id/r2v-window/creation/character_refs" &&
          Array.isArray(op.value) &&
          op.value.length === 0,
      ),
    ).toBe(true);
  });
});
