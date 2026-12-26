"use client";

import {
  CheckIcon,
  GraduationCapIcon,
  LightbulbIcon,
  RocketIcon,
  ZapIcon,
} from "lucide-react";
import type { ReactNode } from "react";

import {
  PromptInputActionMenu,
  PromptInputActionMenuContent,
  PromptInputActionMenuItem,
  PromptInputActionMenuTrigger,
  PromptInputButton,
} from "@/components/ai-elements/prompt-input";
import {
  DropdownMenuGroup,
  DropdownMenuLabel,
} from "@/components/ui/dropdown-menu";
import { useI18n } from "@/core/i18n/hooks";
import { cn } from "@/lib/utils";

import { ModeHoverGuide } from "./mode-hover-guide";
import {
  ModelPicker,
  ModelPickerContent,
  ModelPickerTrigger,
} from "./model-picker-content";
import type {
  ComposerModelContext,
  useComposerModelSelection,
} from "./use-composer-model-selection";

type ModelSelection = ReturnType<typeof useComposerModelSelection>;

// 渲染输入框中的模式与推理强度菜单。
export function ComposerModeControls({
  composerLocked,
  knowledgeScopeControl,
  mode,
  selection,
}: {
  composerLocked: boolean;
  knowledgeScopeControl?: ReactNode;
  mode: ComposerModelContext["mode"];
  selection: ModelSelection;
}) {
  const { t } = useI18n();
  const {
    effectiveReasoningEffort,
    handleModeSelect,
    handleReasoningEffortSelect,
    reasoningEffortDescription,
    reasoningEffortLabel,
    reasoningEffortOptions,
    supportReasoningEffort,
    supportThinking,
    thinkingRequired,
  } = selection;
  return (
    <>
      <PromptInputActionMenu>
        <ModeHoverGuide
          mode={
            mode === "flash" ||
            mode === "thinking" ||
            mode === "pro" ||
            mode === "ultra"
              ? mode
              : "flash"
          }
        >
          <PromptInputActionMenuTrigger
            className="max-w-28 gap-1! px-2! sm:max-w-none"
            disabled={composerLocked}
          >
            <div>
              {mode === "flash" && <ZapIcon className="size-3" />}
              {mode === "thinking" && <LightbulbIcon className="size-3" />}
              {mode === "pro" && <GraduationCapIcon className="size-3" />}
              {mode === "ultra" && (
                <RocketIcon className="size-3 text-[#dabb5e]" />
              )}
            </div>
            <div
              className={cn(
                "truncate text-xs font-normal",
                mode === "ultra" ? "golden-text" : "",
              )}
            >
              {(mode === "flash" && t.inputBox.flashMode) ||
                (mode === "thinking" && t.inputBox.reasoningMode) ||
                (mode === "pro" && t.inputBox.proMode) ||
                (mode === "ultra" && t.inputBox.ultraMode)}
            </div>
          </PromptInputActionMenuTrigger>
        </ModeHoverGuide>
        <PromptInputActionMenuContent className="w-80">
          <DropdownMenuGroup>
            <DropdownMenuLabel className="text-muted-foreground text-xs">
              {t.inputBox.mode}
            </DropdownMenuLabel>
            <PromptInputActionMenu>
              {!thinkingRequired && (
                <PromptInputActionMenuItem
                  className={cn(
                    mode === "flash"
                      ? "text-accent-foreground"
                      : "text-muted-foreground/65",
                  )}
                  onSelect={() => handleModeSelect("flash")}
                >
                  <div className="flex flex-col gap-2">
                    <div className="flex items-center gap-1 font-bold">
                      <ZapIcon
                        className={cn(
                          "mr-2 size-4",
                          mode === "flash" && "text-accent-foreground",
                        )}
                      />
                      {t.inputBox.flashMode}
                    </div>
                    <div className="pl-7 text-xs">
                      {t.inputBox.flashModeDescription}
                    </div>
                  </div>
                  {mode === "flash" ? (
                    <CheckIcon className="ml-auto size-4" />
                  ) : (
                    <div className="ml-auto size-4" />
                  )}
                </PromptInputActionMenuItem>
              )}
              {supportThinking && (
                <PromptInputActionMenuItem
                  className={cn(
                    mode === "thinking"
                      ? "text-accent-foreground"
                      : "text-muted-foreground/65",
                  )}
                  onSelect={() => handleModeSelect("thinking")}
                >
                  <div className="flex flex-col gap-2">
                    <div className="flex items-center gap-1 font-bold">
                      <LightbulbIcon
                        className={cn(
                          "mr-2 size-4",
                          mode === "thinking" && "text-accent-foreground",
                        )}
                      />
                      {t.inputBox.reasoningMode}
                    </div>
                    <div className="pl-7 text-xs">
                      {t.inputBox.reasoningModeDescription}
                    </div>
                  </div>
                  {mode === "thinking" ? (
                    <CheckIcon className="ml-auto size-4" />
                  ) : (
                    <div className="ml-auto size-4" />
                  )}
                </PromptInputActionMenuItem>
              )}
              <PromptInputActionMenuItem
                className={cn(
                  mode === "pro"
                    ? "text-accent-foreground"
                    : "text-muted-foreground/65",
                )}
                onSelect={() => handleModeSelect("pro")}
              >
                <div className="flex flex-col gap-2">
                  <div className="flex items-center gap-1 font-bold">
                    <GraduationCapIcon
                      className={cn(
                        "mr-2 size-4",
                        mode === "pro" && "text-accent-foreground",
                      )}
                    />
                    {t.inputBox.proMode}
                  </div>
                  <div className="pl-7 text-xs">
                    {t.inputBox.proModeDescription}
                  </div>
                </div>
                {mode === "pro" ? (
                  <CheckIcon className="ml-auto size-4" />
                ) : (
                  <div className="ml-auto size-4" />
                )}
              </PromptInputActionMenuItem>
              <PromptInputActionMenuItem
                className={cn(
                  mode === "ultra"
                    ? "text-accent-foreground"
                    : "text-muted-foreground/65",
                )}
                onSelect={() => handleModeSelect("ultra")}
              >
                <div className="flex flex-col gap-2">
                  <div className="flex items-center gap-1 font-bold">
                    <RocketIcon
                      className={cn(
                        "mr-2 size-4",
                        mode === "ultra" && "text-[#dabb5e]",
                      )}
                    />
                    <div className={cn(mode === "ultra" && "golden-text")}>
                      {t.inputBox.ultraMode}
                    </div>
                  </div>
                  <div className="pl-7 text-xs">
                    {t.inputBox.ultraModeDescription}
                  </div>
                </div>
                {mode === "ultra" ? (
                  <CheckIcon className="ml-auto size-4" />
                ) : (
                  <div className="ml-auto size-4" />
                )}
              </PromptInputActionMenuItem>
            </PromptInputActionMenu>
          </DropdownMenuGroup>
        </PromptInputActionMenuContent>
      </PromptInputActionMenu>
      {knowledgeScopeControl}
      {supportReasoningEffort && mode !== "flash" && (
        <PromptInputActionMenu>
          <PromptInputActionMenuTrigger
            className="hidden gap-1! px-2! sm:inline-flex"
            disabled={composerLocked}
          >
            <div className="text-xs font-normal">
              {t.inputBox.reasoningEffort}:{" "}
              {reasoningEffortLabel(effectiveReasoningEffort)}
            </div>
          </PromptInputActionMenuTrigger>
          <PromptInputActionMenuContent className="w-70">
            <DropdownMenuGroup>
              <DropdownMenuLabel className="text-muted-foreground text-xs">
                {t.inputBox.reasoningEffort}
              </DropdownMenuLabel>
              <PromptInputActionMenu>
                {reasoningEffortOptions.map((effort) => (
                  <PromptInputActionMenuItem
                    key={effort}
                    className={cn(
                      effectiveReasoningEffort === effort
                        ? "text-accent-foreground"
                        : "text-muted-foreground/65",
                    )}
                    onSelect={() => handleReasoningEffortSelect(effort)}
                  >
                    <div className="flex flex-col gap-2">
                      <div className="flex items-center gap-1 font-bold">
                        {reasoningEffortLabel(effort)}
                      </div>
                      {reasoningEffortDescription(effort) && (
                        <div className="pl-2 text-xs">
                          {reasoningEffortDescription(effort)}
                        </div>
                      )}
                    </div>
                    {effectiveReasoningEffort === effort ? (
                      <CheckIcon className="ml-auto size-4" />
                    ) : (
                      <div className="ml-auto size-4" />
                    )}
                  </PromptInputActionMenuItem>
                ))}
              </PromptInputActionMenu>
            </DropdownMenuGroup>
          </PromptInputActionMenuContent>
        </PromptInputActionMenu>
      )}
    </>
  );
}

// 模型弹层独立渲染，继续使用当前会话的选择状态。
export function ComposerModelPicker({
  composerLocked,
  selection,
}: {
  composerLocked: boolean;
  selection: ModelSelection;
}) {
  const {
    handleModelSelect,
    modelDialogOpen,
    models,
    selectedModel,
    setModelDialogOpen,
  } = selection;
  return (
    <ModelPicker open={modelDialogOpen} onOpenChange={setModelDialogOpen}>
      <ModelPickerTrigger asChild>
        <PromptInputButton
          className="max-w-40 min-w-0 sm:max-w-56"
          disabled={composerLocked}
        >
          <div className="flex min-w-0 flex-col text-left">
            <span className="flex-1 truncate text-left text-xs font-normal">
              {selectedModel?.display_name}
            </span>
          </div>
        </PromptInputButton>
      </ModelPickerTrigger>
      <ModelPickerContent
        open={modelDialogOpen}
        models={models}
        selectedModelName={selectedModel?.name}
        onModelSelect={handleModelSelect}
      />
    </ModelPicker>
  );
}
