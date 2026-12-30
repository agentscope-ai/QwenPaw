const host = window.QwenPaw;
const { createElement: h, useEffect, useRef, useState } = host.host.React;
const app = host.paw.forApp("pawlive");
const isDesktop = () => window.__TAURI_INTERNALS__?.metadata?.currentWindow?.label === "pawlive";
const modelKey = (model) => JSON.stringify([model.provider_id, model.model]);
const isDecision = (model) => model?.model_type === "decision";
const isRealtime = (model) => model?.model_type === "realtime";
const canSelect = (model, forRouting) => isDecision(model) ? forRouting : model.image_support !== false;

const micWorklet = `
class Mic extends AudioWorkletProcessor {
  constructor() {
    super();
    this.frame = new Int16Array(320);
    this.used = 0;
  }
  process([[samples = []] = []]) {
    for (const sample of samples) {
      this.frame[this.used++] = Math.max(-1, Math.min(1, sample)) * 32767;
      if (this.used === this.frame.length) {
        this.port.postMessage(this.frame.buffer);
        this.used = 0;
      }
    }
    return true;
  }
}
registerProcessor("pawlive-mic", Mic);
`;

async function openVoice(signal) {
  const context = new AudioContext({ sampleRate: 16000 });
  let stream, socket, clock = 0;
  const queued = new Set();
  const clear = () => {
    for (const source of queued) source.stop();
    queued.clear();
    clock = 0;
  };
  const close = () => {
    stream?.getTracks().forEach((track) => track.stop());
    socket?.close();
    if (context.state !== "closed") void context.close();
  };
  signal.addEventListener("abort", close, { once: true });
  try {
    if (context.sampleRate !== 16000) throw new Error("microphone_sample_rate");
    await context.resume();
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    signal.throwIfAborted();
    const worklet = URL.createObjectURL(new Blob([micWorklet], { type: "text/javascript" }));
    try {
      await context.audioWorklet.addModule(worklet);
    } finally {
      URL.revokeObjectURL(worklet);
    }
    const mic = context.createMediaStreamSource(stream);
    const tap = new AudioWorkletNode(context, "pawlive-mic", { channelCount: 1, channelCountMode: "explicit" });
    mic.connect(tap).connect(context.destination);
    return {
      attach(url, token) {
        socket = new WebSocket(url);
        socket.binaryType = "arraybuffer";
        socket.onopen = () => socket.send(token);
        tap.port.onmessage = ({ data }) => {
          if (socket.readyState === WebSocket.OPEN && socket.bufferedAmount < 16000) socket.send(data);
        };
        socket.onmessage = ({ data }) => {
          if (data === "clear") return clear();
          if (!(data instanceof ArrayBuffer)) return;
          const pcm = new Int16Array(data);
          const buffer = context.createBuffer(1, pcm.length, 24000);
          buffer.getChannelData(0).set(Float32Array.from(pcm, (sample) => sample / 32768));
          const source = context.createBufferSource();
          source.buffer = buffer;
          source.connect(context.destination);
          queued.add(source);
          source.onended = () => queued.delete(source);
          const at = Math.max(context.currentTime + 0.02, clock);
          source.start(at);
          clock = at + buffer.duration;
        };
      },
      mute(muted) {
        stream.getAudioTracks().forEach((track) => { track.enabled = !muted; });
      },
    };
  } catch (error) {
    close();
    throw error;
  }
}

const errors = {
  desktop_locked: "桌面已锁定。解锁后可重新开始。",
  main_display_changed: "主显示器已切换，请重新开始。",
  screen_recording_permission_required: "请在系统设置中允许 QwenPaw PawLive 录制屏幕，再重新开始。",
  target_required: "请先选择一个后台窗口。",
  no_previous_window: "还没有上一个后台窗口。",
  window_not_found: "未找到已打开的目标窗口。",
  app_not_found: "系统和桌面画面都未能确认这个应用。试试完整应用名称。",
  ambiguous_app: "系统找到了多个同名应用。请提供更准确的名称。",
  background_open_failed: "macOS 未能确认应用已打开。",
  app_inference_failed: "模型未能完成应用名称匹配，请试试完整应用名。",
  app_launch_declined: "已取消打开应用。",
  app_launch_timeout: "打开应用的确认已超时。",
  stale_action: "已取消尚未发出的动作。",
  target_in_use: "目标应用处于前台。切到其他应用后可重新发出指令。",
  target_changed: "窗口已改变，请重新选择。",
  target_has_popup: "目标有活动弹层，请关闭弹层后重试。",
  tab_unsupported: "无法确认这个窗口支持后台切换标签。",
  tab_ambiguous: "无法确定要操作的标签组。",
  tab_at_edge: "这个方向没有相邻标签。",
  scroll_ambiguous: "无法确定要滚动的区域。",
  ambiguous_route: "无法确认事件会到达目标窗口。",
  keyboard_target_unknown: "无法确认目标窗口会收到快捷键。",
  no_progress_terminal: "多次操作后未确认到变化，已停止重复尝试。",
  accessibility_permission_required: "请在系统设置中允许 QwenPaw PawLive 使用辅助功能。",
  event_post_permission_required: "请在系统设置中允许 QwenPaw PawLive 使用辅助功能。",
  permissions_revoked: "请检查 QwenPaw PawLive 的屏幕录制权限。",
  planner_model_unavailable: "所选视觉规划模型不可用，请重新选择。",
  invalid_recovery_planner: "请选择与主规划模型不同的备用模型。",
  planner_model_failed: "视觉规划模型请求失败。",
  planner_rate_limited: "视觉规划模型请求过于频繁，请稍后重试。",
  planner_value_out_of_range: "规划给出的数值超出了当前控件的范围。",
  planner_control_bounds_unknown: "当前控件没有提供可核验的上限或下限。",
  planner_control_unavailable: "当前画面没有提供规划指令要用的控件或操作。",
  planner_invalid_command: "视觉规划模型返回了无效指令。",
  planner_stream_incomplete: "视觉规划模型输出中断。",
  planner_stream_conflict: "视觉规划模型的流式输出前后不一致。",
  target_not_requested: "规划尝试切换到一个未指定的窗口。若要切换，请提供应用或窗口标题。",
  capture_failed: "暂时无法读取目标窗口画面。",
  effect_unknown: "无法确认上一动作的效果，请检查窗口。",
  router_model_unavailable: "所选模型不可用，请停止后重新选择。",
  router_request_failed: "模型请求失败，请重试或检查模型配置和图片支持。",
  router_timeout: "模型响应超时，请重试。",
  router_invalid_output: "模型返回的路由结果不符合格式，请重试。",
  realtime_model_failed: "无法继续连接百炼实时模型，请检查模型权限与网络。",
};

const direction = { up: "上", down: "下", left: "左", right: "右" };

const visualAction = {
  click: "点击", target_click: "后台目标点击 (⌘)", move: "移动指针", type: "输入文字", type_text: "输入文字",
  set_value: "设定数值", select: "选择", confirm: "确认", drag: "拖拽", press_key: "按键",
  hold: "按住鼠标", drag_to: "按住移动", release: "松开鼠标",
};
const planPhase = {
  authorizing: "正在定位后台窗口", observing: "正在看图", planning: "正在规划",
  waiting_for_paint: "等待网页更新 · 可以让后台窗口露出一角",
  listening: "等待应用声音",
  executing: "正在后台执行", done: "规划结束", model_done: "模型判断完成 · 未独立核验",
  blocked: "需要你处理", cancelled: "已停止",
};

function describeAction(action) {
  switch (action.type) {
    case "launch_app": return `打开 ${action.app}`;
    case "switch_window": return !action.app ? "选择后台窗口" : `切到 ${windowName(action)}`;
    case "previous_window": return "切回上一个窗口";
    case "switch_tab": return action.direction === "next" ? "切到下一个标签页" : "切到上一个标签页";
    case "scroll": return !action.direction ? "滚动" : `向${direction[action.direction]}滚动 ${action.count} ${action.unit === "page" ? "页" : "步"}`;
    default: return visualAction[action.type] ?? "后台操作";
  }
}

function windowName({ app, title }) {
  return title ? `${app} · ${title}` : app;
}

function describeDecision(decision, planner) {
  switch (decision.route) {
    case "listen": return ["继续听", { screen: "等待画面变化", progress: "等待任务结果" }[decision.until]];
    case "reply": return ["直接回复", decision.text];
    case "plan": return [planner ? "视觉规划" : "视觉规划 · 仅预览", decision.goal];
    case "local": return ["本地动作", describeAction(decision.action)];
  }
}

function describeReceipt(receipt) {
  const { dispatch, effect, via, error, evidence, sent_parts, total_parts } = receipt;
  if (dispatch === "unknown") return "结果未知，请检查目标窗口";
  if (via === "launch" && dispatch === "sent") {
    if (receipt.window_selected) return "已打开并选中后台窗口";
    if (error) return `已打开应用 · ${errors[error] ?? error}`;
    return "已打开应用";
  }
  if (sent_parts > 0 && sent_parts < total_parts) return `已发送部分动作（${sent_parts}/${total_parts}）`;
  if (effect === "verified") {
    if (via === "target") return "已选中后台窗口";
    if (receipt.action.type === "switch_tab" && evidence) return `已确认切换标签 ${evidence.from} → ${evidence.to}`;
    return receipt.action.type === "scroll" ? "已确认窗口内容滚动" : "已核验";
  }
  if (dispatch === "sent") return "已发送 · 效果未确认";
  return errors[error] ?? `未执行${error ? `（${error}）` : ""}`;
}

const css = `
  .pawlive-input {
    box-sizing: border-box; min-height: 100vh; padding: 16px 20px;
    background: var(--app-surface, #fff); color: var(--app-text, #222);
    font: 14px/1.5 -apple-system, BlinkMacSystemFont, sans-serif;
    display: grid; align-content: start; gap: 8px;
  }
  .pawlive-input header { position: sticky; top: 0; z-index: 1; background: inherit; display: flex; justify-content: space-between; align-items: center; gap: 12px; }
  .pawlive-input h1, .pawlive-input p { margin: 0; }
  .pawlive-input h1 { font-size: 23px; }
  .pawlive-input label { display: grid; gap: 6px; font-weight: 600; }
  .pawlive-input .pawlive-planning { display: flex; align-items: center; }
  .pawlive-input textarea, .pawlive-input button, .pawlive-input select {
    color: inherit; background: var(--app-surface-raised, #fff);
    border: 1px solid var(--app-border-strong, #ccc); border-radius: 9px;
    font: inherit; padding: 8px 12px;
  }
  .pawlive-input textarea { min-height: 64px; resize: vertical; box-sizing: border-box; width: 100%; font-weight: 400; }
  .pawlive-models { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
  .pawlive-input select { width: 100%; min-width: 0; }
  .pawlive-input button { cursor: pointer; }
  .pawlive-input textarea:focus-visible, .pawlive-input button:focus-visible { outline: 2px solid var(--app-focus-ring, #4367a1); }
  .pawlive-input small { color: var(--app-text-secondary, #666); font-variant-numeric: tabular-nums; }
  .pawlive-input [role="alert"] { color: var(--app-error-text, #cf1322); }
  .pawlive-input section { border-top: 1px solid var(--app-border-strong, #ccc); padding-top: 8px; }
  .pawlive-input section p { max-height: 70px; overflow: auto; overflow-wrap: anywhere; white-space: pre-wrap; }
`;

function PawLiveInput() {
  const run = useRef(null);
  const [phase, setPhase] = useState("idle");
  const [text, setText] = useState("");
  const [tick, setTick] = useState(null);
  const [execution, setExecution] = useState(null);
  const [error, setError] = useState("");
  const [models, setModels] = useState([]);
  const [selected, setSelected] = useState("");
  const [planner, setPlanner] = useState("");
  const [recovery, setRecovery] = useState("");
  const [navigation, setNavigation] = useState("");
  const [planning, setPlanning] = useState(false);
  const [hedge, setHedge] = useState(false);
  const [catalogError, setCatalogError] = useState(false);
  const [catalogVersion, setCatalogVersion] = useState(0);
  const [muted, setMuted] = useState(false);
  const [spoken, setSpoken] = useState("");

  useEffect(() => {
    if (!isDesktop()) return;
    const controller = new AbortController();
    setCatalogError(false);
    app.api.get("/models", { signal: controller.signal }).then(({ models, selected, planner_selected: savedPlanner }) => {
      if (controller.signal.aborted) return;
      setModels(models);
      const restore = (saved, forRouting) => (current) => {
        const key = current || (saved && modelKey(saved));
        return models.some((model) => canSelect(model, forRouting) && modelKey(model) === key) ? key : "";
      };
      setSelected(restore(selected, true));
      setPlanner(restore(savedPlanner, false));
    }).catch(() => {
      if (!controller.signal.aborted) setCatalogError(true);
    });
    return () => controller.abort();
  }, [catalogVersion]);

  useEffect(() => {
    const abort = () => run.current?.controller.abort();
    window.addEventListener("pagehide", abort);
    return () => {
      const active = run.current;
      run.current = null;
      active?.controller.abort();
      window.removeEventListener("pagehide", abort);
    };
  }, []);

  async function start() {
    const model = models.find((item) => modelKey(item) === selected && canSelect(item, true));
    if (run.current || !model) return;
    const active = {
      controller: new AbortController(), id: null,
      desired: "", acknowledged: "", sending: false, composing: false,
    };
    const { signal } = active.controller;
    run.current = active;
    setText("");
    setSpoken("");
    setMuted(false);
    setTick(null);
    setExecution(null);
    setError("");
    setPhase("starting");
    try {
      if (isRealtime(model)) {
        try {
          active.voice = await openVoice(signal);
        } catch {
          if (!signal.aborted) setError("无法使用麦克风。请检查 QwenPaw 的麦克风权限。");
          return;
        }
      }
      const visual = (key) => models.find((item) => modelKey(item) === key && canSelect(item, false));
      const chosen = planning && visual(planner);
      const backup = chosen && visual(recovery);
      const navigator = chosen && visual(navigation);
      const slot = ({ provider_id, model }) => ({ provider_id, model });
      const body = {
        ...slot(model), routing_mode: planning ? "full" : "three_routes",
        ...(chosen ? { planner: slot(chosen) } : {}),
        ...(chosen && hedge ? { hedge_planner: true } : {}),
        ...(backup ? { recovery_planner: slot(backup) } : {}),
        ...(navigator ? { navigation_planner: slot(navigator) } : {}),
      };
      for await (const event of app.api.events("/live", {
        method: "POST", body, signal,
      })) {
        if (run.current !== active || signal.aborted) break;
        const data = JSON.parse(event.data);
        if (data.execution) setExecution(data.execution);
        if (event.event === "ready") {
          active.id = data.session_id;
          if (active.voice) active.voice.attach(data.media_url, data.media_token);
          setPhase("ready");
        } else if (["tick", "route", "execution"].includes(event.event)) {
          setTick(data);
          if (active.voice) {
            setText(data.caption ?? "");
            setSpoken(data.voice_reply ?? "");
          }
        } else if (event.event === "error") {
          setError(errors[data.code] ?? `PawLive 无法继续（${data.code}）`);
          break;
        } else if (event.event === "stopped") {
          break;
        }
      }
    } catch (cause) {
      if (!signal.aborted) {
        setError(errors[cause.detail] ?? "PawLive 无法开始，请检查模型选择后重试。");
        setCatalogVersion((version) => version + 1);
      }
    } finally {
      active.controller.abort();
      if (run.current === active) {
        run.current = null;
        setPhase("idle");
        setText("");
        setTick(null);
      }
    }
  }

  async function sync(value) {
    const active = run.current;
    if (!active?.id) return;
    active.desired = value;
    if (active.sending) return;
    active.sending = true;
    const { signal } = active.controller;
    try {
      while (!active.stopping && !signal.aborted && active.desired !== active.acknowledged) {
        const text = active.desired;
        await app.api.post(`/live/${active.id}/transcript`, { text }, { signal });
        active.acknowledged = text;
        if (!signal.aborted) setError("");
      }
    } catch {
      if (!signal.aborted && !active.stopping) {
        setError("同步文字失败，正在结束本次会话。");
        void stop();
      }
    } finally {
      active.sending = false;
    }
  }

  async function confirmLaunch(actionId, confirmed) {
    const active = run.current;
    if (!active?.id || active.stopping || active.composing || active.desired !== active.acknowledged) return;
    try {
      await app.api.post(`/live/${active.id}/launch-confirmation`,
        { action_id: actionId, confirmed }, { signal: active.controller.signal });
    } catch {
      if (run.current === active && !active.stopping) setError("打开应用的确认已失效。");
    }
  }

  async function stop() {
    const active = run.current;
    if (!active || active.stopping) return;
    active.stopping = true;
    if (!active.id) {
      active.controller.abort();
      return;
    }
    setPhase("stopping");
    const request = new AbortController();
    const timeout = setTimeout(() => request.abort(), 2000);
    try {
      const data = await app.api.post(`/live/${active.id}/stop`, undefined, { signal: request.signal });
      if (run.current === active && data?.execution) setExecution(data.execution);
    } catch {
      if (run.current === active) setError("停止结果未确认。");
    } finally {
      clearTimeout(timeout);
      active.controller.abort();
    }
  }

  async function retry() {
    const active = run.current;
    if (!active?.id) return;
    try {
      await app.api.post(`/live/${active.id}/retry`, undefined, { signal: active.controller.signal });
    } catch {
      if (!active.controller.signal.aborted) setError("未能重试，请重新开始。");
    }
  }

  if (!isDesktop()) {
    return h("p", null, "请在 macOS 的 QwenPaw 桌面端打开 PawLive。");
  }
  const routerModel = models.find((model) => modelKey(model) === selected);
  const realtime = isRealtime(routerModel);
  const status = phase === "starting" ? "正在连接"
    : phase === "ready" ? (realtime ? "语音已连接 · 只共享当前选中的窗口" : "正在采集主显示器 · 每秒提交一次")
    : phase === "stopping" ? "正在停止" : realtime ? "开始后可以直接说话" : "开始后可输入文字，模拟实时转写";
  const frame = (number) => number == null ? "缺帧" : `F${number}`;
  const routing = tick?.routing;
  const isCurrent = realtime || routing?.text_length === Array.from(text).length;
  const rawDecision = routing?.decision;
  const decision = isCurrent && rawDecision && (planning || rawDecision.route !== "plan")
    ? describeDecision(rawDecision, planner) : null;
  const pending = phase === "ready" ? execution?.pending : null;
  const recent = execution?.recent ?? [];
  const receipt = (result) => h("div", { key: result.action_id },
    h("p", null, `${describeAction(result.action)} · ${describeReceipt(result)}`),
    h("small", null, `${result.target ? windowName(result.target) + " · " : ""}${result.elapsed_ms} ms`),
  );
  const plan = planning && execution?.planner;
  const plannerModel = models.find((model) => modelKey(model) === planner);
  const modelSelect = (name, value, setValue, placeholder, forRouting = false, exclude = "") => h("label", null, name,
      h("select", {
        value, disabled: phase !== "idle",
        onChange: (event) => setValue(event.currentTarget.value),
      },
        h("option", { value: "" }, placeholder),
        ...models.filter((model) => (forRouting || canSelect(model, false)) && modelKey(model) !== exclude).map((model) => h("option", {
          key: modelKey(model), value: modelKey(model), disabled: !canSelect(model, forRouting),
        }, `${model.provider_name} / ${model.model_name}${
          isRealtime(model) ? "（实时音视频）" : isDecision(model) ? "（决策模型 · 文字）"
            : model.image_support == null ? "（图片能力未确认）" : model.image_support ? "" : "（不支持图片）"}`)),
      ),
    );
  return h("main", { className: "pawlive-input" },
    h("style", null, css),
    h("header", null,
      h("h1", null, "PawLive"),
      phase === "idle"
        ? h("button", { onClick: start, disabled: !selected || catalogError }, "开始")
        : h("button", { onClick: stop, disabled: phase === "stopping" }, phase === "stopping" ? "正在停止" : "停止"),
    ),
    h("div", { className: "pawlive-models" },
      modelSelect("快速路由模型", selected, setSelected, "选择模型", true),
      planning && modelSelect("视觉规划模型", planner, (key) => {
        setPlanner(key);
        setHedge(false);
        setRecovery("");
        setNavigation("");
      }, "仅预览"),
      planning && planner && modelSelect("备用规划模型", recovery, setRecovery, "不启用", false, planner),
      planning && planner && modelSelect("计时导航模型", navigation, setNavigation, "沿用视觉规划模型", false, planner),
    ),
    h("label", { className: "pawlive-planning" }, h("input", {
      type: "checkbox", checked: planning, disabled: phase !== "idle",
      onChange: (event) => setPlanning(event.currentTarget.checked),
    }), "启用视觉规划"),
    planning && planner && h("label", { className: "pawlive-planning" }, h("input", {
      type: "checkbox", checked: hedge, disabled: phase !== "idle",
      onChange: (event) => setHedge(event.currentTarget.checked),
    }), "主模型 2 秒未响应时并行补发一次（可能额外计费）"),
    phase === "idle" && h("button", { onClick: () => setCatalogVersion((version) => version + 1) }, "刷新模型列表"),
    phase === "idle" && h("small", null,
      realtime
        ? "开启后，麦克风和当前选中窗口的画面会发送给百炼。"
        : isDecision(routerModel)
        ? "决策模型根据转写和任务进度分类，直接回复使用固定短句。"
        : "主屏与转写会发送给快速路由模型。应用名未匹配时也会发送应用名称列表。",
      planning && plannerModel
        ? `任务窗口的画面和可用控件会发送给 ${plannerModel.provider_name} / ${plannerModel.model_name}。`
        : "模型调用可能产生费用。",
      planning && planner && recovery && "规划受阻时，备用模型也会收到任务、画面、控件和近期操作，可能产生额外费用。",
      planning && planner && navigation && "计时任务连续按键时，导航模型会收到任务、窗口画面和近期按键，可能产生额外费用。"),
    h("p", { role: "status" }, status),
    realtime && phase === "ready" && h("div", { className: "pawlive-models" },
      h("button", { onClick: () => {
        run.current?.voice?.mute(!muted);
        setMuted(!muted);
      } }, muted ? "打开麦克风" : "关闭麦克风"),
      h("button", { onClick: () => {
        const active = run.current;
        if (active?.id) void app.api.post(`/live/${active.id}/stop-task`, undefined, {
          signal: active.controller.signal,
        }).catch(() => setError("未能停止当前任务。"));
      } }, "停止任务"),
    ),
    h("label", null, "实时转写",
      h("textarea", {
        value: text, disabled: phase !== "ready", readOnly: realtime,
        placeholder: realtime ? "语音转写会显示在这里" : "输入文字模拟转写，继续在末尾追加",
        onChange: (event) => {
          const value = event.currentTarget.value;
          setText(value);
          if (!run.current?.composing && !event.nativeEvent.isComposing) void sync(value);
        },
        onCompositionStart: () => {
          if (run.current) run.current.composing = true;
        },
        onCompositionEnd: (event) => {
          if (run.current) run.current.composing = false;
          setText(event.currentTarget.value);
          void sync(event.currentTarget.value);
        },
      }),
    ),
    realtime && spoken && h("p", null, spoken),
    phase === "ready" && h("section", { "aria-label": "路由结果", "aria-live": "polite" },
      isCurrent && routing?.error
        ? h("div", null, h("p", { role: "alert" }, errors[routing.error]), h("button", { onClick: retry }, "重试"))
        : decision
          ? h("div", null, h("strong", null, decision[0]), decision[1] && h("p", null, decision[1]),
              !realtime && h("small", null, `F${routing.source_tick} · ${routing.latency_ms} ms`))
          : h("p", null, text ? (isCurrent && routing?.phase === "running" ? "正在判断…" : "等待判断…") : "继续听"),
    ),
    (phase === "ready" || recent.length > 0 || plan) && h("section",
      { "aria-label": "本地执行", "aria-live": "polite" },
      phase === "ready" && h("p", null, execution?.target
        ? `后台目标 · ${windowName(execution.target)}` : "尚未选择后台目标"),
      pending?.phase === "confirm_launch" ? h("div", null,
        h("p", null, `是否需要 PawLive 在后台打开这个应用：${pending.proposed_app}`),
        ...[[true, "打开"], [false, "取消"]].map(([confirmed, label]) => h("button", {
          key: label, disabled: pending.text_length !== Array.from(text).length,
          onClick: () => void confirmLaunch(pending.action_id, confirmed),
        }, label)),
      ) : pending && h("p", null, pending.phase === "queued" ? "等待执行" : "正在后台执行"),
      plan && h("div", null,
        h("p", null, (plan.recovery ? "备用模型 · " : plan.fast_navigation ? "计时导航 · " : "") + planPhase[plan.phase]),
        plan.turn > 0 && h("small", null, "第 " + plan.turn + " 轮 · 已复用预检 " + plan.reused + " 步"),
        (plan.message || plan.reason) && h("p", null, plan.message ?? errors[plan.reason] ?? plan.reason),
      ),
      recent.length > 0 && receipt(recent[0]),
      recent.length > 1 && h("details", null, h("summary", null, "更早的回执"), ...recent.slice(1).map(receipt)),
    ),
    tick?.submitted != null && h("small", null,
      `已提交 ${tick.submitted} 次 · ${frame(tick.previous)} → ${frame(tick.current)} · 缺帧 ${tick.missing} · 模型请求 ${routing.calls} 次`,
    ),
    error && h("p", { role: "alert" }, error),
  );
}

app.ui.registerPage({ component: PawLiveInput });
