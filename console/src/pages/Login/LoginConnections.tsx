import { useEffect, useId, useRef, useState, type PointerEvent } from "react";
import {
  ApartmentOutlined,
  SafetyCertificateOutlined,
  BookOutlined,
  PauseOutlined,
  CaretRightOutlined,
} from "@ant-design/icons";
import styles from "./index.module.less";

const features = [
  {
    label: "知识沉淀",
    title: "让团队经验，成为共同的知识",
    text: "个人资料与企业知识各有归属，按需检索，让每次工作都有据可循。",
    icon: <BookOutlined />,
  },
  {
    label: "智能协作",
    title: "从一个问题，到协作完成",
    text: "连接适合的智能体，在同一个工作空间里延续思考与行动。",
    icon: <ApartmentOutlined />,
  },
  {
    label: "权限可控",
    title: "让连接建立在清晰的边界之上",
    text: "按用户、知识库和会话授权，协作时保留资料的来源与访问边界。",
    icon: <SafetyCertificateOutlined />,
  },
];

export default function LoginConnections() {
  const [active, setActive] = useState(0);
  const [paused, setPaused] = useState(false);
  const [reduced, setReduced] = useState(
    () =>
      window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false,
  );
  const [hidden, setHidden] = useState(() => document.hidden);
  const scene = useRef<HTMLDivElement>(null);
  const frame = useRef<number | null>(null);
  const gradientId = useId().replace(/:/g, "");
  const motionPaused = paused || reduced || hidden;

  const resetPointer = () => {
    if (frame.current !== null) cancelAnimationFrame(frame.current);
    frame.current = null;
    scene.current?.style.setProperty("--pointer-x", "0px");
    scene.current?.style.setProperty("--pointer-y", "0px");
  };

  useEffect(() => {
    const preference = window.matchMedia("(prefers-reduced-motion: reduce)");
    const change = () => setReduced(preference.matches);
    const visibility = () => {
      // Background tabs can defer React commits; pause decoration immediately.
      scene.current?.parentElement?.setAttribute(
        "data-motion-paused",
        String(document.hidden || paused || reduced),
      );
      if (document.hidden) resetPointer();
      setHidden(document.hidden);
    };
    preference.addEventListener("change", change);
    document.addEventListener("visibilitychange", visibility);
    return () => {
      preference.removeEventListener("change", change);
      document.removeEventListener("visibilitychange", visibility);
      if (frame.current !== null) cancelAnimationFrame(frame.current);
    };
  }, [paused, reduced]);

  useEffect(() => {
    if (motionPaused) resetPointer();
  }, [motionPaused]);

  const movePointer = (event: PointerEvent<HTMLDivElement>) => {
    if (motionPaused || event.pointerType === "touch") return;
    const bounds = event.currentTarget.getBoundingClientRect();
    const x = (event.clientX - bounds.left) / bounds.width - 0.5;
    const y = (event.clientY - bounds.top) / bounds.height - 0.5;
    if (frame.current !== null) cancelAnimationFrame(frame.current);
    frame.current = requestAnimationFrame(() => {
      scene.current?.style.setProperty("--pointer-x", `${x * 18}px`);
      scene.current?.style.setProperty("--pointer-y", `${y * 14}px`);
      frame.current = null;
    });
  };

  return (
    <div className={styles.connectionArea} data-motion-paused={motionPaused}>
      <div
        className={styles.network}
        ref={scene}
        onPointerMove={movePointer}
        onPointerLeave={resetPointer}
      >
        <div className={styles.sceneBackdrop} aria-hidden="true" />
        <svg
          viewBox="0 0 680 400"
          className={styles.networkSvg}
          aria-hidden="true"
        >
          <defs>
            <radialGradient
              id={`${gradientId}-sphere`}
              cx="35%"
              cy="28%"
              r="75%"
            >
              <stop stopColor="#ffffff" stopOpacity="0.95" />
              <stop offset="0.45" stopColor="#a6d7ff" stopOpacity="0.5" />
              <stop offset="0.85" stopColor="#3c87f5" stopOpacity="0.24" />
              <stop offset="1" stopColor="#2674ee" stopOpacity="0.45" />
            </radialGradient>
            <linearGradient id={`${gradientId}-line`} x1="0" x2="1">
              <stop stopColor="#3c7bef" stopOpacity="0.1" />
              <stop offset="0.48" stopColor="#4e9eff" />
              <stop offset="1" stopColor="#63d5ef" stopOpacity="0.2" />
            </linearGradient>
            <clipPath id={`${gradientId}-clip`}>
              <circle cx="340" cy="200" r="116" />
            </clipPath>
          </defs>
          <g className={styles.orbitTracks}>
            <ellipse
              cx="340"
              cy="200"
              rx="284"
              ry="116"
              transform="rotate(-16 340 200)"
            />
            <ellipse
              cx="340"
              cy="200"
              rx="231"
              ry="154"
              transform="rotate(24 340 200)"
            />
            <ellipse
              cx="340"
              cy="200"
              rx="172"
              ry="172"
              strokeDasharray="2 9"
            />
            <path
              d="M64 292 Q340 246 620 92 M110 75 Q340 185 558 332"
              strokeDasharray="3 7"
            />
          </g>
          <g className={styles.flowTracks} stroke={`url(#${gradientId}-line)`}>
            <ellipse
              cx="340"
              cy="200"
              rx="284"
              ry="116"
              transform="rotate(-16 340 200)"
              pathLength="100"
            />
            <ellipse
              cx="340"
              cy="200"
              rx="231"
              ry="154"
              transform="rotate(24 340 200)"
              pathLength="100"
            />
          </g>
          <g className={styles.globe}>
            <circle
              cx="340"
              cy="200"
              r="116"
              fill={`url(#${gradientId}-sphere)`}
              stroke="#60a0f3"
              strokeOpacity="0.38"
            />
            <g
              clipPath={`url(#${gradientId}-clip)`}
              className={styles.globeLines}
            >
              {[32, 65, 94].map((radius) => (
                <ellipse key={radius} cx="340" cy="200" rx={radius} ry="116" />
              ))}
              {[157, 200, 243].map((cy) => (
                <ellipse key={cy} cx="340" cy={cy} rx="115" ry="29" />
              ))}
              <path d="M224 200 H456 M340 84 V316" />
              <g className={styles.globeSweep}>
                <ellipse cx="340" cy="200" rx="116" ry="42" />
              </g>
            </g>
          </g>
          <g className={styles.starPoints}>
            {[
              [101, 168],
              [194, 61],
              [512, 89],
              [581, 240],
              [429, 347],
              [148, 309],
              [300, 32],
              [509, 297],
            ].map(([cx, cy], index) => (
              <circle
                key={cx}
                cx={cx}
                cy={cy}
                r={index % 2 ? 3 : 4}
                style={{ animationDelay: `${index * -0.6}s` }}
              />
            ))}
          </g>
        </svg>
        <div className={styles.core} aria-hidden="true">
          <div className={styles.coreTile}>
            <span className={styles.coreMark}>W</span>
          </div>
          <strong>WeldonAgent</strong>
          <small>CONNECT YOUR POSSIBILITIES</small>
        </div>
        {features.map((feature, index) => (
          <button
            type="button"
            key={feature.label}
            className={`${styles.networkNode} ${styles[`node${index}`]}`}
            aria-label={`探索${feature.label}`}
            aria-pressed={active === index}
            onClick={() => setActive(index)}
          >
            <span className={styles.nodeIcon} aria-hidden="true">
              {feature.icon}
            </span>
            <span>
              <strong>{feature.label}</strong>
              <small>
                {
                  [
                    "你的知识，随时可用",
                    "连接想法与行动",
                    "每次协作，安心可控",
                  ][index]
                }
              </small>
            </span>
            <span className={styles.nodeSignal} aria-hidden="true" />
          </button>
        ))}
        <span className={styles.sceneCaption} aria-hidden="true">
          KNOWLEDGE · INTELLIGENCE · CONNECTION
        </span>
      </div>
      <div
        className={styles.featureControls}
        role="group"
        aria-label="了解平台能力"
      >
        {features.map((feature, index) => (
          <button
            key={feature.label}
            type="button"
            aria-pressed={active === index}
            onClick={() => setActive(index)}
          >
            <span className={styles.featureNumber} aria-hidden="true">
              0{index + 1}
            </span>
            <span>{feature.label}</span>
          </button>
        ))}
      </div>
      <div className={styles.featureCopy} aria-live="polite">
        <strong>{features[active].title}</strong>
        <p>{features[active].text}</p>
      </div>
      <button
        type="button"
        className={styles.motionControl}
        aria-pressed={paused || reduced}
        disabled={reduced}
        onClick={() => setPaused((value) => !value)}
      >
        <span aria-hidden="true">
          {paused || reduced ? <CaretRightOutlined /> : <PauseOutlined />}
        </span>
        {reduced ? "已减少动态效果" : paused ? "开启动效" : "暂停动效"}
      </button>
    </div>
  );
}
