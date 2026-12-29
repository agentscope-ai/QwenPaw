import { RatioControl } from "./RuntimeVisuals";
import { IconButton } from "@/components/interaction/IconButton";
import { LimitInput } from "./LimitInput";
import { useConfigAutoSave } from "../configAutoSaveContext";
import {
  GATE_DEFINITIONS,
  gateDefinition,
  TEMPLATES,
  uniqueValue,
  normalizeLoopModeName,
  buildCustomLoopMode,
  hasDuplicateLoopModeName,
  reorderCustomGates,
} from "./agentLoopHelpers";
import { NumberStepper } from "@/components/interaction/NumberStepper";
import { SettingsField } from "@/components/interaction/SettingsField";
import { Collapse } from "antd";
import { useEffect, useState } from "react";
import { useSettingsSearchRequest } from "@/pages/SettingsCenter/SettingsSearchRequest";
import type { SettingsSearchTarget } from "@/plugins/settingsSearch";
import {
  Checkbox,
  Form,
  Select,
  Switch,
  Input,
  Button,
  Tabs,
  Tag,
  Modal,
  Dropdown,
} from "@agentscope-ai/design";
import {
  Plus,
  Trash2,
  ChevronDown,
  ChevronUp,
  ChevronRight,
  GripVertical,
  Copy,
  Sparkles,
  Terminal,
} from "lucide-react";
import {
  DndContext,
  PointerSensor,
  useSensor,
  useSensors,
  type DragEndEvent,
} from "@dnd-kit/core";
import {
  SortableContext,
  useSortable,
  verticalListSortingStrategy,
} from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import { useTranslation } from "react-i18next";
import type {
  CustomGateType,
  CustomLoopModeConfig,
  GateInstanceConfig,
} from "@/api/types";
import { AdvisorModeTab } from "./AdvisorModeTab";
import { BuiltInIntro, LockedGateCard } from "./LoopModeShared";
import styles from "../index.module.less";
import loopStyles from "./AgentLoopCard.module.less";

function IterationSection() {
  const { t } = useTranslation();
  const form = Form.useFormInstance();
  const enabled = Form.useWatch(["loop", "iteration", "enabled"], form);

  return (
    <>
      <SettingsField
        name={["loop", "iteration", "enabled"]}
        label={t("agentConfig.iterationEnabled", "Enable Iteration Limit")}
        valuePropName="checked"
      >
        <Switch />
      </SettingsField>
      {enabled && (
        <SettingsField
          name={["loop", "iteration", "max_iterations"]}
          label={t("agentConfig.iterationMaxIterations", "Maximum Iterations")}
        >
          <NumberStepper min={1} max={500} suffix={t("runtimeDesign.times")} />
        </SettingsField>
      )}
    </>
  );
}

function DoomLoopSection() {
  const { t } = useTranslation();
  const form = Form.useFormInstance();
  const enabled = Form.useWatch(["loop", "doom_loop", "enabled"], form);
  const stages = Form.useWatch(["loop", "doom_loop", "stages"], form) || [];
  const actionOptions = [
    {
      value: "modify_prompt",
      label: t("agentConfig.doomLoopWarnAction", "Send Reminder"),
    },
    {
      value: "stop",
      label: t("agentConfig.doomLoopStopAction", "Pause & Ask for Help"),
    },
  ];

  return (
    <>
      <SettingsField
        name={["loop", "doom_loop", "enabled"]}
        label={t(
          "agentConfig.loopMode.enableRepetitionProtection",
          "Enable repetition protection",
        )}
        valuePropName="checked"
      >
        <Switch />
      </SettingsField>

      {enabled && (
        <>
          <Collapse
            ghost
            expandIconPosition="start"
            items={[
              {
                key: "rules",
                label: (
                  <span className={styles.strategyLabel}>
                    <span>
                      {t("runtimeDesign.stages", "Repetition protection")}
                    </span>
                    <small>
                      {t("runtimeDesign.stageCount", "Stages · {{count}}", {
                        count: stages.length,
                      })}
                    </small>
                  </span>
                ),
                forceRender: true,
                children: (
                  <>
                    <div className={styles.templateRows}>
                      <SettingsField
                        name={["loop", "doom_loop", "window_size"]}
                        label={t(
                          "agentConfig.doomLoopWindowSize",
                          "Detection Range",
                        )}
                      >
                        <NumberStepper
                          min={2}
                          max={20}
                          suffix={t("runtimeDesign.times")}
                        />
                      </SettingsField>
                      <SettingsField
                        name={["loop", "doom_loop", "similarity_threshold"]}
                        label={t(
                          "agentConfig.doomLoopSimilarity",
                          "Match Sensitivity",
                        )}
                        tooltip={t(
                          "agentConfig.doomLoopSimilarityTooltip",
                          "How similar actions must be to count as repetition (lower = stricter)",
                        )}
                      >
                        <RatioControl
                          label={t("agentConfig.doomLoopSimilarity")}
                          min={0}
                          max={100}
                          step={5}
                        />
                      </SettingsField>
                    </div>
                    <Form.List name={["loop", "doom_loop", "stages"]}>
                      {(fields, { add, remove }) => (
                        <div className={loopStyles.ruleList}>
                          {fields.map(({ key, name, ...rest }) => (
                            <div key={key} className={loopStyles.ruleRow}>
                              <div className={loopStyles.stageHeading}>
                                <strong>
                                  {t("runtimeDesign.stage", "Stage {{count}}", {
                                    count: name + 1,
                                  })}
                                </strong>
                                <Button
                                  type="text"
                                  aria-label={
                                    t("agentConfig.loopMode.removeRule") +
                                    " " +
                                    (name + 1)
                                  }
                                  onClick={() => remove(name)}
                                >
                                  {t("runtimeDesign.removeStage")}
                                </Button>
                              </div>
                              <SettingsField
                                {...rest}
                                name={[name, "after"]}
                                label={
                                  <span>
                                    {t("agentConfig.doomLoopAfter", "After")}
                                  </span>
                                }
                                rules={[{ required: true }]}
                              >
                                <NumberStepper
                                  min={1}
                                  suffix={t("runtimeDesign.times")}
                                />
                              </SettingsField>

                              <SettingsField
                                {...rest}
                                name={[name, "action"]}
                                label={
                                  <span>
                                    {t("agentConfig.doomLoopAction", "Action")}
                                  </span>
                                }
                                rules={[{ required: true }]}
                              >
                                <Select options={actionOptions} />
                              </SettingsField>

                              <SettingsField
                                {...rest}
                                name={[name, "prompt"]}
                                label={
                                  <span>
                                    {t("agentConfig.doomLoopPrompt", "Message")}
                                  </span>
                                }
                              >
                                <Input.TextArea
                                  autoSize={{ minRows: 2, maxRows: 6 }}
                                  placeholder={t(
                                    "agentConfig.doomLoopPromptPlaceholder",
                                    "Reminder message or pause reason...",
                                  )}
                                />
                              </SettingsField>
                            </div>
                          ))}
                          <Button
                            type="dashed"
                            onClick={() =>
                              add({
                                after:
                                  stages.length === 0
                                    ? 3
                                    : (stages[stages.length - 1]?.after ?? 0) +
                                      1,
                                action: "modify_prompt",
                                prompt: "",
                              })
                            }
                            icon={<Plus size={14} />}
                          >
                            {t("agentConfig.doomLoopAddStage", "Add Rule")}
                          </Button>
                        </div>
                      )}
                    </Form.List>
                  </>
                ),
              },
            ]}
          />
        </>
      )}
    </>
  );
}

function RubricDecisionField({ name }: { name: (string | number)[] }) {
  const { t } = useTranslation();
  const label = t("agentConfig.rubricUseDecisionModel");
  return (
    <SettingsField
      name={name}
      label={
        <span className={styles.editorTitle}>
          <span>{label}</span>
          <small>{t("agentConfig.rubricUseDecisionModelHelp")}</small>
        </span>
      }
      valuePropName="checked"
    >
      <Checkbox aria-label={label} />
    </SettingsField>
  );
}

function RubricSection() {
  const { t } = useTranslation();
  const form = Form.useFormInstance();
  const enabled = Form.useWatch(["loop", "rubric", "enabled"], form);

  return (
    <>
      <SettingsField
        name={["loop", "rubric", "enabled"]}
        label={t(
          "agentConfig.rubricEnabled",
          "Enable qualitative completion check",
        )}
        valuePropName="checked"
      >
        <Switch />
      </SettingsField>
      {enabled && (
        <>
          <p className={loopStyles.introLine}>{t("agentConfig.rubricDesc")}</p>
          <RubricDecisionField
            name={["loop", "rubric", "use_decision_model"]}
          />
          <SettingsField
            name={["loop", "rubric", "prompt"]}
            label={t(
              "agentConfig.rubricPrompt",
              "Natural-language completion criteria",
            )}
          >
            <Input.TextArea
              autoSize={{ minRows: 2, maxRows: 5 }}
              placeholder={t(
                "agentConfig.rubricPromptPlaceholder",
                "You did not call any tool. If the task is complete, confirm. Otherwise, continue with tool calls.",
              )}
            />
          </SettingsField>

          <SettingsField
            name={["loop", "rubric", "max_interventions"]}
            label={t(
              "agentConfig.rubricMaxInterventions",
              "Maximum evaluation rounds",
            )}
          >
            <NumberStepper min={1} max={10} />
          </SettingsField>
        </>
      )}
    </>
  );
}

function DefaultModeTab() {
  const { t } = useTranslation();
  return (
    <div className={styles.templateRows}>
      <BuiltInIntro
        description={t("agentConfig.loopMode.defaultDescription")}
      />
      <DoomLoopSection />
      <IterationSection />
      <RubricSection />
    </div>
  );
}

function GoalModeTab() {
  const { t } = useTranslation();
  return (
    <div className={styles.templateRows}>
      <BuiltInIntro
        description={t(
          "agentConfig.loopMode.goalDescription",
          "The agent checks goal completion before stopping, subject to the iteration and token limits.",
        )}
      />
      <SettingsField
        name={["loop", "goal", "max_iterations"]}
        label={
          <span className={loopStyles.inlineLabel}>
            <span className={styles.dependentNames}>
              {t("agentConfig.loopMode.goalTurnTitle")}
            </span>
            <span>
              {t("agentConfig.loopMode.maxGoalTurns", "Maximum goal turns")}
            </span>
          </span>
        }
      >
        <NumberStepper
          min={1}
          max={500}
          aria-label={t(
            "agentConfig.loopMode.maxGoalTurns",
            "Maximum goal turns",
          )}
          aria-description={t("agentConfig.loopMode.goalTurnDescription")}
          suffix={t("runtimeDesign.times")}
        />
      </SettingsField>
      <SettingsField
        name={["loop", "goal", "max_tokens"]}
        label={
          <span className={loopStyles.inlineLabel}>
            <span className={styles.dependentNames}>
              {t("agentConfig.loopMode.goalBudgetTitle")}
            </span>
            <span>
              {t("agentConfig.loopMode.maxGoalTokens", "Maximum goal tokens")}
            </span>
          </span>
        }
      >
        <LimitInput
          kind="tokens"
          aria-description={t("agentConfig.loopMode.goalBudgetDescription")}
          label={t("agentConfig.loopMode.maxGoalTokens")}
        />
      </SettingsField>
    </div>
  );
}

function MissionModeTab() {
  const { t } = useTranslation();
  return (
    <div className={styles.templateRows}>
      <BuiltInIntro
        description={t(
          "agentConfig.loopMode.missionDescription",
          "The agent continues until all stories pass or it reaches the iteration limit.",
        )}
      />
      <SettingsField
        name={["loop", "mission", "max_iterations"]}
        label={
          <span className={loopStyles.inlineLabel}>
            <span className={styles.dependentNames}>
              {t("agentConfig.loopMode.missionIterationTitle")}
            </span>
            <span>
              {t(
                "agentConfig.loopMode.defaultMaxMissionIterations",
                "Default maximum execution rounds",
              )}
            </span>
          </span>
        }
      >
        <NumberStepper
          min={1}
          max={100}
          aria-label={t(
            "agentConfig.loopMode.defaultMaxMissionIterations",
            "Default maximum execution rounds",
          )}
          aria-description={t(
            "agentConfig.loopMode.defaultMaxMissionIterationsTooltip",
          )}
          suffix={t("runtimeDesign.times")}
        />
      </SettingsField>
      <SettingsField
        name={["loop", "mission", "max_retries_per_story"]}
        label={
          <span className={loopStyles.inlineLabel}>
            <span className={styles.dependentNames}>
              {t("agentConfig.loopMode.workerAttemptsTitle")}
            </span>
            <span>
              {t(
                "agentConfig.loopMode.maxRetriesPerStory",
                "Maximum retries per Story",
              )}
            </span>
          </span>
        }
      >
        <NumberStepper
          min={0}
          max={10}
          aria-label={t(
            "agentConfig.loopMode.maxRetriesPerStory",
            "Maximum retries per Story",
          )}
          aria-description={t("agentConfig.loopMode.maxRetriesPerStoryTooltip")}
          suffix={t("runtimeDesign.times")}
        />
      </SettingsField>
      <LockedGateCard
        searchLabels={[
          t("agentConfig.loopMode.defaultVerificationInstructions"),
          t("agentConfig.loopMode.defaultVerifyCommand"),
        ]}
        title={t(
          "agentConfig.loopMode.missionVerificationTitle",
          "Mission verification policy",
        )}
      >
        <div className={styles.verificationFields}>
          {" "}
          <SettingsField
            name={["loop", "mission", "default_verification_instructions"]}
            label={
              <span className={styles.editorTitle}>
                <span>
                  {t(
                    "agentConfig.loopMode.defaultVerificationInstructions",
                    "Verification guidance (optional)",
                  )}
                </span>
                <small>
                  {t(
                    "agentConfig.loopMode.defaultVerificationInstructionsHelp",
                    "Natural-language guidance applied to every Mission verifier.",
                  )}
                </small>
              </span>
            }
          >
            <Input.TextArea
              autoSize={{ minRows: 3, maxRows: 6 }}
              maxLength={4000}
              placeholder={t(
                "agentConfig.loopMode.defaultVerificationInstructionsPlaceholder",
                "For example: Check Windows path handling and inspect the rendered UI.",
              )}
            />
          </SettingsField>
          <SettingsField
            name={["loop", "mission", "default_verify_command"]}
            label={
              <span className={styles.editorTitle}>
                <span>
                  {t(
                    "agentConfig.loopMode.defaultVerifyCommand",
                    "Default test command (optional)",
                  )}
                </span>
                <small>
                  {t(
                    "agentConfig.loopMode.defaultVerifyCommandHelp",
                    "The verifier attempts this through normal tools and permissions. /mission --verify overrides it.",
                  )}
                </small>
              </span>
            }
          >
            <Input
              allowClear
              prefix={<Terminal size={14} />}
              placeholder={t(
                "agentConfig.loopMode.defaultVerifyCommandPlaceholder",
                "For example: pytest -q",
              )}
            />
          </SettingsField>
        </div>{" "}
      </LockedGateCard>
    </div>
  );
}

function PerToolLimits({
  value = {},
  onChange,
}: {
  value?: Record<string, number>;
  onChange?: (value: Record<string, number>) => void;
}) {
  const { t } = useTranslation();
  const entries = Object.entries(value);
  const updateName = (oldName: string, nextName: string) => {
    const normalized = nextName.trim();
    if (!normalized || (normalized !== oldName && normalized in value)) {
      return false;
    }
    if (normalized === oldName) return true;
    const next = { ...value };
    const limit = next[oldName];
    delete next[oldName];
    next[normalized] = limit;
    onChange?.(next);
    return true;
  };
  const updateLimit = (name: string, limit: number | null) =>
    onChange?.({ ...value, [name]: limit || 1 });
  const addLimit = () => {
    let name = "tool-name";
    let suffix = 2;
    while (name in value) {
      name = `tool-name-${suffix}`;
      suffix += 1;
    }
    onChange?.({ ...value, [name]: 3 });
  };

  return (
    <div className={loopStyles.toolLimitList}>
      {entries.map(([name, limit]) => (
        <div className={loopStyles.toolLimitRow} key={name}>
          <Input
            defaultValue={name}
            aria-label={t("agentConfig.loopMode.toolName", "Tool name")}
            onBlur={(event) => {
              if (!updateName(name, event.target.value)) {
                event.target.value = name;
              }
            }}
            onPressEnter={(event) => event.currentTarget.blur()}
          />
          <NumberStepper
            min={1}
            max={10000}
            value={limit}
            aria-label={t(
              "agentConfig.loopMode.callLimitAria",
              "{{name}} call limit",
              { name },
            )}
            onChange={(next) => updateLimit(name, next)}
          />
          <Button
            type="text"
            icon={<Trash2 size={14} />}
            aria-label={t(
              "agentConfig.loopMode.removeToolLimitAria",
              "Remove {{name}} limit",
              { name },
            )}
            onClick={() => {
              const next = { ...value };
              delete next[name];
              onChange?.(next);
            }}
          />
        </div>
      ))}
      <Button icon={<Plus size={14} />} onClick={addLimit}>
        {t("agentConfig.loopMode.addToolLimit", "Add per-tool limit")}
      </Button>
    </div>
  );
}

function GateParamsEditor({
  modeIndex,
  gateIndex,
  type,
}: {
  modeIndex: number;
  gateIndex: number;
  type: CustomGateType;
}) {
  const { t } = useTranslation();
  const form = Form.useFormInstance();
  const base = [
    "loop",
    "custom_modes",
    modeIndex,
    "gates",
    gateIndex,
    "params",
  ];
  const stages =
    (Form.useWatch([...base, "stages"], {
      form,
      preserve: true,
    }) as Array<{ after?: number }> | undefined) || [];
  if (type === "iteration") {
    return (
      <SettingsField
        name={[...base, "max_iterations"]}
        label={t("agentConfig.loopMode.maxIterations", "Maximum iterations")}
      >
        <NumberStepper min={1} max={500} />
      </SettingsField>
    );
  }
  if (type === "doom_loop") {
    return (
      <>
        <div className={styles.templateRows}>
          <SettingsField
            name={[...base, "window_size"]}
            label={t("agentConfig.loopMode.historyWindow", "History window")}
          >
            <NumberStepper min={2} max={20} suffix={t("runtimeDesign.times")} />
          </SettingsField>
          <SettingsField
            name={[...base, "similarity_threshold"]}
            label={t(
              "agentConfig.loopMode.similarityThreshold",
              "Similarity threshold",
            )}
          >
            <RatioControl
              label={t("agentConfig.loopMode.similarityThreshold")}
              min={0}
              max={100}
              step={5}
            />
          </SettingsField>
        </div>
        <Form.List name={[...base, "stages"]}>
          {(fields, { add, remove }) => (
            <div className={loopStyles.ruleList}>
              {fields.map(({ key, name, ...rest }) => (
                <div key={key} className={loopStyles.ruleRow}>
                  <div className={loopStyles.stageHeading}>
                    <strong>
                      {t("runtimeDesign.stage", "Stage {{count}}", {
                        count: name + 1,
                      })}
                    </strong>
                    <Button
                      type="text"
                      aria-label={
                        t("agentConfig.loopMode.removeRule") + " " + (name + 1)
                      }
                      onClick={() => remove(name)}
                    >
                      {t("runtimeDesign.removeStage")}
                    </Button>
                  </div>
                  <SettingsField
                    {...rest}
                    name={[name, "after"]}
                    label={
                      <span>{t("agentConfig.doomLoopAfter", "After")}</span>
                    }
                    rules={[{ required: true }]}
                  >
                    <NumberStepper min={1} />
                  </SettingsField>
                  <SettingsField
                    {...rest}
                    name={[name, "action"]}
                    label={
                      <span>{t("agentConfig.doomLoopAction", "Action")}</span>
                    }
                    rules={[{ required: true }]}
                  >
                    <Select
                      options={[
                        {
                          value: "modify_prompt",
                          label: t(
                            "agentConfig.doomLoopWarnAction",
                            "Send Reminder",
                          ),
                        },
                        {
                          value: "stop",
                          label: t(
                            "agentConfig.doomLoopStopAction",
                            "Stop Loop",
                          ),
                        },
                      ]}
                    />
                  </SettingsField>
                  <SettingsField
                    {...rest}
                    name={[name, "prompt"]}
                    label={
                      <span>{t("agentConfig.doomLoopPrompt", "Message")}</span>
                    }
                  >
                    <Input.TextArea autoSize={{ minRows: 2, maxRows: 6 }} />
                  </SettingsField>
                </div>
              ))}
              <Button
                type="dashed"
                icon={<Plus size={14} />}
                onClick={() =>
                  add({
                    after:
                      stages.length === 0
                        ? 3
                        : (stages[stages.length - 1]?.after ?? 0) + 1,
                    action: "modify_prompt",
                    prompt: "",
                  })
                }
              >
                {t("agentConfig.doomLoopAddStage", "Add Rule")}
              </Button>
            </div>
          )}
        </Form.List>
      </>
    );
  }
  if (type === "token_budget") {
    return (
      <>
        <div className={styles.templateRows}>
          <SettingsField
            name={[...base, "max_total_tokens"]}
            label={t(
              "agentConfig.loopMode.totalTokens",
              "Maximum total tokens",
            )}
          >
            <NumberStepper min={1} />
          </SettingsField>
          <SettingsField
            name={[...base, "max_prompt_tokens"]}
            label={t(
              "agentConfig.loopMode.promptTokens",
              "Maximum input tokens",
            )}
          >
            <NumberStepper min={1} />
          </SettingsField>
        </div>
        <SettingsField
          name={[...base, "max_completion_tokens"]}
          label={t(
            "agentConfig.loopMode.completionTokens",
            "Maximum output tokens",
          )}
        >
          <NumberStepper min={1} />
        </SettingsField>
      </>
    );
  }
  if (type === "timeout") {
    return (
      <SettingsField
        name={[...base, "max_seconds"]}
        label={t("agentConfig.loopMode.maxSeconds", "Maximum seconds")}
      >
        <NumberStepper min={1} max={86400} />
      </SettingsField>
    );
  }
  if (type === "tool_call_budget") {
    return (
      <>
        <SettingsField
          name={[...base, "max_calls"]}
          label={t("agentConfig.loopMode.allToolCalls", "All tool calls")}
        >
          <NumberStepper min={1} max={10000} />
        </SettingsField>
        <SettingsField
          name={[...base, "per_tool"]}
          label={t("agentConfig.loopMode.perToolLimits", "Per-tool limits")}
        >
          <PerToolLimits />
        </SettingsField>
      </>
    );
  }
  if (type === "qualitative_rubric") {
    return (
      <>
        <RubricDecisionField name={[...base, "use_decision_model"]} />
        <SettingsField
          name={[...base, "rubric"]}
          label={t(
            "agentConfig.loopMode.qualitativeRubric",
            "Natural-language completion criteria",
          )}
          extra={t(
            "agentConfig.loopMode.qualitativeRubricHelp",
            "Triggered only for text responses without tool calls. The agent continues when work remains.",
          )}
        >
          <Input.TextArea autoSize={{ minRows: 2, maxRows: 5 }} />
        </SettingsField>
        <SettingsField
          name={[...base, "max_evaluations"]}
          label={t(
            "agentConfig.loopMode.maxEvaluations",
            "Maximum evaluation rounds",
          )}
        >
          <NumberStepper min={1} max={10} />
        </SettingsField>
      </>
    );
  }
  return (
    <>
      <SettingsField
        name={[...base, "prompt"]}
        label={t(
          "agentConfig.loopMode.completionPrompt",
          "Completion check prompt",
        )}
        extra={t(
          "agentConfig.loopMode.completionPromptHelp",
          "Describe when the result is complete. QwenPaw automatically injects the completion-signal output instruction.",
        )}
      >
        <Input.TextArea autoSize={{ minRows: 3, maxRows: 7 }} />
      </SettingsField>
      <div className={styles.templateRows}>
        <SettingsField
          name={[...base, "completion_signal"]}
          label={t(
            "agentConfig.loopMode.completionSignal",
            "Completion signal",
          )}
        >
          <Input
            maxLength={64}
            aria-description={t("agentConfig.loopMode.completionSignalHelp")}
          />
        </SettingsField>
        <SettingsField
          name={[...base, "max_evaluations"]}
          label={t(
            "agentConfig.loopMode.maxEvaluations",
            "Maximum evaluation rounds",
          )}
        >
          <NumberStepper min={1} max={10} />
        </SettingsField>
      </div>
      <p className={loopStyles.editorHint}>
        {t(
          "agentConfig.loopMode.completionRubricHelp",
          "Triggered after text responses without tool calls. The agent outputs the completion signal when done; otherwise it keeps working until the maximum evaluation rounds is reached.",
        )}
      </p>
    </>
  );
}

function SortableGateCard({
  modeIndex,
  gateIndex,
  last,
  gate,
  onRemove,
  onMove,
}: {
  modeIndex: number;
  gateIndex: number;
  last: boolean;
  gate: GateInstanceConfig;
  onRemove: () => void;
  onMove: (offset: number) => void;
}) {
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState(gate.type === "completion_rubric");
  const definition = gateDefinition(gate.type);
  const title = t(definition.titleKey, definition.title);
  const { attributes, listeners, setNodeRef, transform, transition } =
    useSortable({ id: gate.id });
  return (
    <div
      ref={setNodeRef}
      className={loopStyles.gateCard}
      style={{ transform: CSS.Transform.toString(transform), transition }}
    >
      <div className={loopStyles.gateSummary}>
        <button
          type="button"
          className={loopStyles.dragHandle}
          {...attributes}
          {...listeners}
          aria-label={t("agentConfig.loopMode.moveGateAria", "Move {{title}}", {
            title,
          })}
        >
          <GripVertical size={15} />
        </button>

        <button
          type="button"
          className={loopStyles.gateCopy}
          aria-expanded={expanded}
          onClick={() => setExpanded((value) => !value)}
        >
          <strong>{title}</strong>
          <small>{t(definition.descriptionKey, definition.description)}</small>
        </button>
        <div className={loopStyles.gateActions}>
          <IconButton
            type="text"
            label={t("chat.groups.moveUp", "Move up")}
            icon={ChevronUp}
            disabled={gateIndex === 0}
            onClick={() => onMove(-1)}
          />
          <IconButton
            type="text"
            label={t("chat.groups.moveDown", "Move down")}
            icon={ChevronDown}
            disabled={last}
            onClick={() => onMove(1)}
          />
          <IconButton
            type="text"
            label={t("agentConfig.loopMode.removeGate", "Remove gate")}
            icon={Trash2}
            onClick={onRemove}
          />
          <IconButton
            type="text"
            label={title}
            aria-expanded={expanded}
            icon={expanded ? ChevronDown : ChevronRight}
            onClick={() => setExpanded((v) => !v)}
          />
        </div>
      </div>
      {expanded && (
        <div className={loopStyles.gateDetails}>
          <div className={styles.templateRows}>
            <GateParamsEditor
              modeIndex={modeIndex}
              gateIndex={gateIndex}
              type={gate.type}
            />
          </div>
        </div>
      )}
    </div>
  );
}

function CustomModeEditor({
  modeIndex,
  onDelete,
  onDuplicate,
}: {
  modeIndex: number;
  onDelete: () => void;
  onDuplicate: () => void;
}) {
  const { t } = useTranslation();
  const form = Form.useFormInstance();
  const scheduleSave = useConfigAutoSave();
  const gates =
    (Form.useWatch(["loop", "custom_modes", modeIndex, "gates"], {
      form,
      preserve: true,
    }) as GateInstanceConfig[]) || [];
  const sensors = useSensors(useSensor(PointerSensor));
  const path = ["loop", "custom_modes", modeIndex, "gates"];
  const updateGates = (next: GateInstanceConfig[]) => {
    form.setFieldValue(path, next);
    form.setFieldValue(
      ["loop", "custom_modes", modeIndex, "enabled"],
      next.some((gate) => gate.enabled),
    );
    scheduleSave();
  };
  const usedTypes = new Set(gates.map((gate) => gate.type));
  const claimedGroups = new Set(
    gates
      .map((gate) => gateDefinition(gate.type).exclusiveGroup)
      .filter((group): group is string => Boolean(group)),
  );
  const available = GATE_DEFINITIONS.filter(
    (definition) =>
      !usedTypes.has(definition.type) &&
      !(
        definition.exclusiveGroup &&
        claimedGroups.has(definition.exclusiveGroup)
      ),
  );

  const addGate = (type: CustomGateType) => {
    const definition = gateDefinition(type);
    updateGates([
      ...gates,
      {
        id: `${type}-${Date.now()}`,
        type,
        enabled: true,
        params: structuredClone(definition.defaults),
      },
    ]);
  };
  const moveGate = (index: number, offset: number) => {
    const target = index + offset;
    if (target < 0 || target >= gates.length) return;
    updateGates(reorderCustomGates(gates, index, target));
  };
  const removeGate = (index: number) => {
    const next = gates.filter((_, itemIndex) => itemIndex !== index);
    updateGates(next);
  };
  const onDragEnd = ({ active, over }: DragEndEvent) => {
    if (!over || active.id === over.id) return;
    const from = gates.findIndex((gate) => gate.id === active.id);
    const to = gates.findIndex((gate) => gate.id === over.id);
    updateGates(reorderCustomGates(gates, from, to));
  };

  return (
    <div className={styles.templateRows}>
      <div className={loopStyles.customHeader}>
        <div>
          <Tag className={loopStyles.customTag}>
            <Sparkles size={11} />
            {t("agentConfig.loopMode.custom", "Custom")}
          </Tag>
          <p>
            {t(
              "agentConfig.loopMode.customDescription",
              "Build a saved pipeline from QwenPaw-owned gates.",
            )}
          </p>
        </div>
        <div>
          <Button type="text" icon={<Copy size={14} />} onClick={onDuplicate}>
            {t("agentConfig.loopMode.duplicate", "Duplicate")}
          </Button>
          <Button
            danger
            type="text"
            icon={<Trash2 size={14} />}
            onClick={onDelete}
          >
            {t("agentConfig.loopMode.delete", "Delete")}
          </Button>
        </div>
      </div>
      <SettingsField
        name={["loop", "custom_modes", modeIndex, "name"]}
        label={t("agentConfig.loopMode.displayName", "Display name")}
        rules={[
          { required: true, whitespace: true },
          {
            validator: (_, value: string) => {
              const modes = form.getFieldValue([
                "loop",
                "custom_modes",
              ]) as CustomLoopModeConfig[];
              if (hasDuplicateLoopModeName(modes || [], value, modeIndex)) {
                return Promise.reject(
                  new Error(
                    t(
                      "agentConfig.loopMode.duplicateModeName",
                      "A loop mode with this name already exists.",
                    ),
                  ),
                );
              }
              return Promise.resolve();
            },
          },
        ]}
      >
        <Input maxLength={80} />
      </SettingsField>
      <SettingsField
        name={["loop", "custom_modes", modeIndex, "slash_command"]}
        label={t("agentConfig.loopMode.slashCommand", "Slash command")}
        rules={[{ required: true }, { pattern: /^[a-z0-9][a-z0-9_-]*$/ }]}
      >
        <Input prefix="/" maxLength={64} />
      </SettingsField>
      <SettingsField
        name={["loop", "custom_modes", modeIndex, "description"]}
        label={t("agentConfig.loopMode.description", "Description")}
      >
        <Input.TextArea autoSize={{ minRows: 2, maxRows: 4 }} maxLength={500} />
      </SettingsField>
      <div className={loopStyles.pipelineToolbar}>
        <div>
          <strong>
            {t("agentConfig.loopMode.gatePipeline", "Gate pipeline")}
          </strong>
          <small>
            {t(
              "agentConfig.loopMode.runsTopToBottom",
              "Runs from top to bottom",
            )}
          </small>
        </div>
        <Dropdown
          trigger={["click"]}
          disabled={!available.length}
          menu={{
            items: available.map((definition) => ({
              key: definition.type,
              icon: definition.icon,
              label: t(definition.titleKey, definition.title),
            })),
            onClick: ({ key }: { key: string }) =>
              addGate(key as CustomGateType),
          }}
        >
          <Button
            className={loopStyles.addGateButton}
            icon={<Plus size={16} />}
            aria-label={t("agentConfig.loopMode.addGate", "Add gate")}
            title={t("agentConfig.loopMode.addGate", "Add gate")}
          />
        </Dropdown>
      </div>
      {!gates.length ? (
        <div className={loopStyles.emptyPipeline}>
          {t(
            "agentConfig.loopMode.emptyPipeline",
            "Add at least one gate before enabling this mode.",
          )}
        </div>
      ) : (
        <DndContext sensors={sensors} onDragEnd={onDragEnd}>
          <SortableContext
            items={gates.map((gate) => gate.id)}
            strategy={verticalListSortingStrategy}
          >
            <div className={loopStyles.gateList}>
              {gates.map((gate, index) => (
                <SortableGateCard
                  key={gate.id}
                  modeIndex={modeIndex}
                  gateIndex={index}
                  last={index === gates.length - 1}
                  gate={gate}
                  onRemove={() => removeGate(index)}
                  onMove={(offset) => moveGate(index, offset)}
                />
              ))}
            </div>
          </SortableContext>
        </DndContext>
      )}
    </div>
  );
}

const templateTargets = {
  default: [
    "iterationEnabled",
    "iterationMaxIterations",
    "loopMode.repetitionTitle",
    "loopMode.iterationTitle",
  ],
  goal: [
    "loopMode.goalTurnTitle",
    "loopMode.maxGoalTurns",
    "loopMode.goalBudgetTitle",
    "loopMode.maxGoalTokens",
  ],
  mission: [
    "loopMode.missionIterationTitle",
    "loopMode.defaultMaxMissionIterations",
    "loopMode.workerAttemptsTitle",
    "loopMode.maxRetriesPerStory",
    "loopMode.missionVerificationTitle",
    "loopMode.defaultVerificationInstructions",
    "loopMode.defaultVerifyCommand",
  ],
  advisor: [
    "loopMode.advisor",
    "loopMode.advisorThinking",
    "loopMode.advisorPlanTitle",
    "loopMode.advisorFollowupTitle",
    "loopMode.advisorOnDemandTitle",
  ],
};
export function AgentLoopCard({
  localSearch,
}: { localSearch?: SettingsSearchTarget | null } = {}) {
  const { t } = useTranslation();
  const form = Form.useFormInstance();
  const scheduleSave = useConfigAutoSave();
  const customModes =
    (Form.useWatch(["loop", "custom_modes"], {
      form,
      preserve: true,
    }) as CustomLoopModeConfig[]) || [];
  const [activeKey, setActiveKey] = useState("default");
  const hostSearch = useSettingsSearchRequest("agent-config");
  const search = localSearch ?? hostSearch;
  useEffect(() => {
    if (!search) return;
    const template = Object.entries(templateTargets).find(([, keys]) =>
      keys.some((key) => t("agentConfig." + key) === search.label),
    );
    if (template) setActiveKey(template[0]);
  }, [search, t]);
  const [creating, setCreating] = useState(false);
  const [newName, setNewName] = useState(() =>
    t("agentConfig.loopMode.newModeName", "New Loop Mode"),
  );
  const [newCommand, setNewCommand] = useState("new-mode");
  const [template, setTemplate] = useState("safe");
  const duplicateNewName = hasDuplicateLoopModeName(customModes, newName);

  const setModes = (modes: CustomLoopModeConfig[]) => {
    form.setFieldValue(["loop", "custom_modes"], modes);
    scheduleSave();
  };
  const createMode = () => {
    const mode = buildCustomLoopMode(
      customModes,
      newName.trim(),
      newCommand.trim(),
      template,
      Date.now(),
      t(
        "agentConfig.loopMode.defaultCustomDescription",
        "A custom gate pipeline.",
      ),
    );
    setModes([...customModes, mode]);
    setActiveKey(`custom:${mode.id}`);
    setCreating(false);
  };
  const duplicateMode = (index: number) => {
    const source = customModes[index];
    const baseId = `${source.id}-copy`;
    const baseCommand = `${source.slash_command}-copy`;
    const copy: CustomLoopModeConfig = {
      ...structuredClone(source),
      id: uniqueValue(baseId, new Set(customModes.map((mode) => mode.id)), 64),
      name: uniqueValue(
        t("agentConfig.loopMode.copyName", "{{name}} Copy", {
          name: source.name,
        }),
        new Set(customModes.map((mode) => normalizeLoopModeName(mode.name))),
        80,
        normalizeLoopModeName,
      ),
      slash_command: uniqueValue(
        baseCommand,
        new Set(customModes.map((mode) => mode.slash_command)),
        64,
      ),
      enabled: source.gates.some((gate) => gate.enabled),
    };
    setModes([...customModes, copy]);
    setActiveKey(`custom:${copy.id}`);
  };
  const deleteMode = (index: number) => {
    setModes(customModes.filter((_, itemIndex) => itemIndex !== index));
    setActiveKey("default");
  };

  const tabItems = [
    {
      key: "default",
      label: (
        <span className={loopStyles.builtInTab}>
          {t("agentConfig.loopMode.defaultTab", "Standard")}
        </span>
      ),
      children: <DefaultModeTab />,
    },
    {
      key: "goal",
      label: (
        <span className={loopStyles.builtInTab}>
          {t("agentConfig.loopMode.goalTab", "Goal")}
        </span>
      ),
      children: <GoalModeTab />,
    },
    {
      key: "mission",
      label: (
        <span className={loopStyles.builtInTab}>
          {t("agentConfig.loopMode.missionTab", "Mission")}
        </span>
      ),
      children: <MissionModeTab />,
    },
    {
      key: "advisor",
      label: (
        <span className={loopStyles.builtInTab}>
          {t("agentConfig.loopMode.advisorTab", "Advisor")}
        </span>
      ),
      children: <AdvisorModeTab />,
    },
    ...customModes.map((mode, index) => ({
      key: `custom:${mode.id}`,
      label: <span className={loopStyles.customTab}>{mode.name}</span>,
      children: (
        <CustomModeEditor
          modeIndex={index}
          onDelete={() => deleteMode(index)}
          onDuplicate={() => duplicateMode(index)}
        />
      ),
    })),
  ];
  return (
    <div className={styles.workspace}>
      <section>
        <h2>{t("runtimeDesign.templates")}</h2>
        <div className={`${styles.workspaceGroup} ${loopStyles.loopCard}`}>
          <Tabs
            activeKey={activeKey}
            onChange={setActiveKey}
            tabBarExtraContent={
              <button
                type="button"
                disabled={customModes.length >= 20}
                aria-label={t(
                  "agentConfig.loopMode.createModeAria",
                  "Create custom loop mode",
                )}
                className={loopStyles.addModeTab}
                onClick={() => setCreating(true)}
              >
                <Plus size={15} />
                {t("runtimeDesign.create")}
              </button>
            }
            items={tabItems}
            size="small"
          />
          <Modal
            width={520}
            title={t(
              "agentConfig.loopMode.createModeTitle",
              "Create custom loop mode",
            )}
            open={creating}
            onCancel={() => setCreating(false)}
            onOk={createMode}
            okButtonProps={{
              disabled:
                !newName.trim() || !newCommand.trim() || duplicateNewName,
            }}
          >
            <div className={loopStyles.createForm}>
              <label>
                {t("agentConfig.loopMode.displayName", "Display name")}
              </label>
              <Input
                maxLength={80}
                value={newName}
                status={duplicateNewName ? "error" : undefined}
                onChange={(event) => setNewName(event.target.value)}
              />
              {duplicateNewName && (
                <small className={loopStyles.fieldError}>
                  {t(
                    "agentConfig.loopMode.duplicateModeName",
                    "A loop mode with this name already exists.",
                  )}
                </small>
              )}
              <label>
                {t("agentConfig.loopMode.slashCommand", "Slash command")}
              </label>
              <Input
                maxLength={64}
                prefix="/"
                value={newCommand}
                onChange={(event) =>
                  setNewCommand(
                    event.target.value
                      .toLowerCase()
                      .replace(/[^a-z0-9_-]/g, ""),
                  )
                }
              />
              <label>
                {t(
                  "agentConfig.loopMode.startingTemplate",
                  "Starting template",
                )}
              </label>
              <Select
                value={template}
                onChange={setTemplate}
                options={[
                  {
                    value: "safe",
                    label: t("agentConfig.loopMode.safeTemplate", "Safe run"),
                  },
                  {
                    value: "research",
                    label: t(
                      "agentConfig.loopMode.researchTemplate",
                      "Budgeted research",
                    ),
                  },
                  {
                    value: "quality",
                    label: t(
                      "agentConfig.loopMode.qualityTemplate",
                      "Quality first",
                    ),
                  },
                  {
                    value: "blank",
                    label: t(
                      "agentConfig.loopMode.blankTemplate",
                      "Blank pipeline",
                    ),
                  },
                ]}
              />
              <div className={loopStyles.templatePreview} aria-live="polite">
                <span>
                  {t(
                    "agentConfig.loopMode.startingPipeline",
                    "Starting pipeline",
                  )}
                </span>
                <div>
                  {TEMPLATES[template].length ? (
                    TEMPLATES[template].map((type) => {
                      const definition = gateDefinition(type);
                      return (
                        <small key={type}>
                          {t(definition.titleKey, definition.title)}
                        </small>
                      );
                    })
                  ) : (
                    <small>
                      {t(
                        "agentConfig.loopMode.blankPipelineHint",
                        "Start empty and add gates later",
                      )}
                    </small>
                  )}
                </div>
              </div>
            </div>
          </Modal>
        </div>
      </section>
    </div>
  );
}
