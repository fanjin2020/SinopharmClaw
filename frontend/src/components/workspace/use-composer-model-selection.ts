"use client";

import { useCallback, useEffect, useMemo, useState } from "react";

import { useI18n } from "@/core/i18n/hooks";
import { useModels } from "@/core/models/hooks";
import {
  getReasoningEffortOptions,
  getResolvedMode,
  type InputMode,
  isThinkingRequired,
  type ReasoningEffortValue,
  reasoningEffortForMode,
  resolveReasoningEffort,
  supportsThinking as modelSupportsThinking,
} from "@/core/models/reasoning";
import type { AgentThreadContext } from "@/core/threads";

export type ComposerModelContext = Omit<
  AgentThreadContext,
  "thread_id" | "is_plan_mode" | "thinking_enabled" | "subagent_enabled"
> & {
  mode: "flash" | "thinking" | "pro" | "ultra" | undefined;
  reasoning_effort?: ReasoningEffortValue;
};

export type ComposerModelChange = (
  // 用户选择只提交本次更改的字段，避免覆盖账号设置。
  context: Partial<ComposerModelContext>,
  options?: { automatic: boolean },
) => void;

// 统一会话模型、交互模式与推理强度的选择规则。
export function useComposerModelSelection({
  agentSkillsLoading,
  context,
  defaultModelName,
  disabled,
  onContextChange,
  polishingInput,
}: {
  agentSkillsLoading: boolean;
  context: ComposerModelContext;
  defaultModelName?: string | null;
  disabled?: boolean;
  onContextChange?: ComposerModelChange;
  polishingInput: boolean;
}) {
  const { t } = useI18n();
  const [modelDialogOpen, setModelDialogOpen] = useState(false);
  const { models } = useModels();
  const selectedModel = useMemo(() => {
    const current = models.find((model) => model.name === context.model_name);
    // 智能体配置与模型列表并行加载。提前写入列表首项会把临时值当作用户选择。
    if (current || agentSkillsLoading) return current;
    return models.find((model) => model.name === defaultModelName) ?? models[0];
  }, [agentSkillsLoading, context.model_name, defaultModelName, models]);

  useEffect(() => {
    if (!selectedModel) return;
    const nextModelName = selectedModel.name;
    const nextMode = getResolvedMode(context.mode, selectedModel);
    // 不同模型接受的推理强度可能不同，按目标模型重新解析。
    const nextEffort = resolveReasoningEffort(
      selectedModel,
      context.reasoning_effort,
    );

    if (
      context.model_name === nextModelName &&
      context.mode === nextMode &&
      context.reasoning_effort === nextEffort
    ) {
      return;
    }

    onContextChange?.(
      {
        ...context,
        model_name: nextModelName,
        mode: nextMode,
        reasoning_effort: nextEffort,
      },
      { automatic: true },
    );
  }, [context, selectedModel, onContextChange]);

  const resolvedModelName = selectedModel?.name;

  const supportThinking = useMemo(
    () => modelSupportsThinking(selectedModel),
    [selectedModel],
  );

  const thinkingRequired = useMemo(
    () => isThinkingRequired(selectedModel),
    [selectedModel],
  );

  // 努力选择来自模型的推理合同(issue #5073),因此
  // 一个只接受 e.g. 低/高/最大从未看到过通用值的提供方。
  const reasoningEffortOptions = useMemo(
    () => getReasoningEffortOptions(selectedModel),
    [selectedModel],
  );

  const supportReasoningEffort = reasoningEffortOptions.length > 0;

  const effectiveReasoningEffort = useMemo(
    () =>
      resolveReasoningEffort(
        selectedModel,
        context.reasoning_effort ??
          reasoningEffortForMode(context.mode ?? "pro", selectedModel),
      ),
    [context.mode, context.reasoning_effort, selectedModel],
  );

  const reasoningEffortLabel = useCallback(
    (effort: string | undefined) => {
      switch (effort) {
        case "minimal":
          return t.inputBox.reasoningEffortMinimal;
        case "low":
          return t.inputBox.reasoningEffortLow;
        case "medium":
          return t.inputBox.reasoningEffortMedium;
        case "high":
          return t.inputBox.reasoningEffortHigh;
        case "xhigh":
          return t.inputBox.reasoningEffortXhigh;
        case "max":
          return t.inputBox.reasoningEffortMax;
        default:
          return effort ?? "";
      }
    },
    [t],
  );

  const reasoningEffortDescription = useCallback(
    (effort: string) => {
      switch (effort) {
        case "minimal":
          return t.inputBox.reasoningEffortMinimalDescription;
        case "low":
          return t.inputBox.reasoningEffortLowDescription;
        case "medium":
          return t.inputBox.reasoningEffortMediumDescription;
        case "high":
          return t.inputBox.reasoningEffortHighDescription;
        case "xhigh":
          return t.inputBox.reasoningEffortXhighDescription;
        case "max":
          return t.inputBox.reasoningEffortMaxDescription;
        default:
          return null;
      }
    },
    [t],
  );

  const handleModelSelect = useCallback(
    (model_name: string) => {
      if (disabled || polishingInput) {
        return;
      }
      const model = models.find((m) => m.name === model_name);
      if (!model) {
        return;
      }
      const mode = getResolvedMode(context.mode, model);
      const reasoning_effort = resolveReasoningEffort(
        model,
        context.reasoning_effort,
      );
      onContextChange?.({
        model_name,
        ...(mode !== context.mode ? { mode } : {}),
        ...(reasoning_effort !== context.reasoning_effort
          ? { reasoning_effort }
          : {}),
      });
      setModelDialogOpen(false);
    },
    [disabled, onContextChange, context, models, polishingInput],
  );

  const handleModeSelect = useCallback(
    (mode: InputMode) => {
      if (disabled || polishingInput) {
        return;
      }
      const nextMode = getResolvedMode(mode, selectedModel);
      onContextChange?.({
        mode: nextMode,
        reasoning_effort: reasoningEffortForMode(nextMode, selectedModel),
      });
    },
    [disabled, onContextChange, polishingInput, selectedModel],
  );

  const handleReasoningEffortSelect = useCallback(
    (effort: ReasoningEffortValue) => {
      if (disabled || polishingInput) {
        return;
      }
      onContextChange?.({
        reasoning_effort: effort,
      });
    },
    [disabled, onContextChange, polishingInput],
  );

  return {
    effectiveReasoningEffort,
    handleModeSelect,
    handleModelSelect,
    handleReasoningEffortSelect,
    modelDialogOpen,
    models,
    reasoningEffortDescription,
    reasoningEffortLabel,
    reasoningEffortOptions,
    resolvedModelName,
    selectedModel,
    setModelDialogOpen,
    supportReasoningEffort,
    supportThinking,
    thinkingRequired,
  };
}
