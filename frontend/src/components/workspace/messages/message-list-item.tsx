import type { Message } from "@langchain/langgraph-sdk";
import {
  CheckIcon,
  FileIcon,
  Loader2Icon,
  PencilIcon,
  ThumbsDownIcon,
  ThumbsUpIcon,
  XIcon,
} from "lucide-react";
import {
  memo,
  useCallback,
  useContext,
  useId,
  useMemo,
  useState,
  type ImgHTMLAttributes,
} from "react";

import { Loader } from "@/components/ai-elements/loader";
import {
  Message as AIElementMessage,
  MessageContent as AIElementMessageContent,
  MessageToolbar,
} from "@/components/ai-elements/message";
import { Task, TaskTrigger } from "@/components/ai-elements/task";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import {
  deleteFeedback,
  upsertFeedback,
  type FeedbackData,
} from "@/core/api/feedback";
import {
  resolveArtifactURL,
  resolveMessageImageURL,
} from "@/core/artifacts/utils";
import {
  type RetrievalSource,
  extractCitationSources,
} from "@/core/citations/sources";
import { readConversationReferences } from "@/core/conversation-references";
import type { Locale } from "@/core/i18n";
import { useI18n } from "@/core/i18n/hooks";
import { studioConfirmation } from "@/core/i18n/locales/studio-confirmation";
import {
  extractContentFromMessage,
  extractReasoningContentFromMessage,
  getMessageCopyData,
  parseUploadedFiles,
  type FileInMessage,
} from "@/core/messages/utils";
import { readReferenceMessageContexts } from "@/core/sidecar";
import {
  parseSlashSkillReference,
  resolveSlashSkillDisplay,
} from "@/core/skills";
import { useSkills } from "@/core/skills/hooks";
import { pathOfThread } from "@/core/threads/utils";
import { isIMEComposing } from "@/lib/ime";
import { cn } from "@/lib/utils";

import { WorkspaceChangeBadge } from "../changes";
import { CitationSourcesPanel } from "../citations/citation-sources-panel";
import { KnowledgeSourcesPanel } from "../citations/knowledge-source";
import { ConversationReferenceChip } from "../conversation-references/conversation-reference-chip";
import { CopyButton } from "../copy-button";
import { ReferenceAttachmentSummary } from "../sidecar/reference-attachments";
import { SlashSkillChip } from "../slash-skill-chip";
import { Tooltip } from "../tooltip";

import { ThreadContext } from "./context";
import { KnowledgeScopeSummary } from "./knowledge-scope-summary";
import { MarkdownContent } from "./markdown-content";
import {
  createMarkdownLinkComponent,
  MessageArtifactPathsContext,
} from "./markdown-link";
import { MessageReasoning } from "./message-reasoning";

function FeedbackButtons({
  threadId,
  runId,
  initialFeedback,
}: {
  threadId: string;
  runId: string;
  initialFeedback: FeedbackData | null;
}) {
  const [feedback, setFeedback] = useState<FeedbackData | null>(
    initialFeedback,
  );
  const [isSubmitting, setIsSubmitting] = useState(false);

  const handleClick = useCallback(
    async (rating: number) => {
      if (isSubmitting) return;
      setIsSubmitting(true);
      try {
        if (feedback?.rating === rating) {
          await deleteFeedback(threadId, runId);
          setFeedback(null);
        } else {
          const result = await upsertFeedback(threadId, runId, rating);
          setFeedback(result);
        }
      } catch {
        // 错误后恢复——反馈状态在捕获时保持不变
      } finally {
        setIsSubmitting(false);
      }
    },
    [threadId, runId, feedback, isSubmitting],
  );

  return (
    <div className="flex gap-1">
      <button
        type="button"
        className={cn(
          "text-muted-foreground hover:text-foreground rounded-md p-1 transition-colors",
          feedback?.rating === 1 && "text-foreground",
        )}
        onClick={() => handleClick(1)}
        disabled={isSubmitting}
      >
        <ThumbsUpIcon
          className={cn("size-4", feedback?.rating === 1 && "fill-current")}
        />
      </button>
      <button
        type="button"
        className={cn(
          "text-muted-foreground hover:text-foreground rounded-md p-1 transition-colors",
          feedback?.rating === -1 && "text-foreground",
        )}
        onClick={() => handleClick(-1)}
        disabled={isSubmitting}
      >
        <ThumbsDownIcon
          className={cn("size-4", feedback?.rating === -1 && "fill-current")}
        />
      </button>
    </div>
  );
}

// 历史记录兼容旧摘要和一次性确认号。只显示完整识别的条件，损坏的记录也不能回显内部指令。
function confirmationSummary(text: string, locale: Locale) {
  if (!/^\/studio-confirm(?:\s|$)/u.test(text)) return null;
  const labels = studioConfirmation[locale];
  const match =
    /^\/studio-confirm\s+(?:[a-f\d]{64}|[a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12})\s+((?:19|20)\d{2}-(?:0[1-9]|1[0-2]))(?:至((?:19|20)\d{2}-(?:0[1-9]|1[0-2])))?(?:\s*(同比|环比))?((?:\s+公司=[\p{L}\p{N}_.-]{1,64})*)$/iu.exec(
      text,
    );
  if (!match) return [labels.previous, labels.unknown].join(" · ");
  const [, start, end, comparison, companies] = match;
  const period = end ? [start, end].join(labels.to) : start;
  const mode =
    comparison === "同比"
      ? labels.year
      : comparison === "环比"
        ? labels.month
        : labels.none;
  const scope = companies
    ? labels.companies +
      " " +
      companies
        .trim()
        .split(/\s+/u)
        .map((entry) => entry.slice(3))
        .join(labels.separator)
    : labels.all;
  return [labels.previous, period, mode, scope].join(" · ");
}

export function MessageListItem({
  className,
  message,
  isLoading,
  feedback,
  runId,
  threadId,
  artifactPaths = [],
  knowledgeSources = [],
  showCopyButton = true,
  showWorkspaceChanges = false,
  durationSeconds,
  canEdit = false,
  editLockedByGoal = false,
  isEditPending = false,
  onEditAndRegenerate,
}: {
  className?: string;
  message: Message;
  isLoading?: boolean;
  threadId: string;
  artifactPaths?: readonly string[];
  knowledgeSources?: readonly RetrievalSource[];
  feedback?: FeedbackData | null;
  runId?: string;
  showCopyButton?: boolean;
  showWorkspaceChanges?: boolean;
  durationSeconds?: number;
  canEdit?: boolean;
  /** 编辑将被允许， 但用于活动目标: 显示锁定的铅笔。 */
  editLockedByGoal?: boolean;
  isEditPending?: boolean;
  onEditAndRegenerate?: (replacementText: string) => void | Promise<boolean>;
}) {
  const { t, locale } = useI18n();
  const editLockedId = useId();
  const isHuman = message.type === "human";
  // 人工消息的显示和复制使用同一份文字。没有工具栏的助手消息无需生成副本。
  const rawText = useMemo(
    () =>
      isHuman || (!isLoading && showCopyButton)
        ? (getMessageCopyData(message) ?? "")
        : "",
    [isHuman, isLoading, showCopyButton, message],
  );
  const summary = useMemo(
    () => (isHuman ? confirmationSummary(rawText, locale) : null),
    [isHuman, rawText, locale],
  );
  const copyData = summary ?? rawText;
  // 追问需要重新核对条件，不能在编辑框中重放已消费的确认号。
  const editable = isHuman && summary === null;
  const editableText = editable ? copyData : "";
  const [isEditing, setIsEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [isSubmittingEdit, setIsSubmittingEdit] = useState(false);
  const trimmedDraft = draft.trim();
  const editSubmitDisabled =
    isEditPending ||
    isSubmittingEdit ||
    trimmedDraft.length === 0 ||
    trimmedDraft === editableText.trim();

  const startEditing = useCallback(() => {
    setDraft(editableText);
    setIsEditing(true);
  }, [editableText]);
  const cancelEditing = useCallback(() => {
    setIsEditing(false);
    setDraft("");
  }, []);
  const submitEdit = useCallback(async () => {
    if (editSubmitDisabled || !onEditAndRegenerate) {
      return;
    }
    setIsSubmittingEdit(true);
    try {
      const result = await onEditAndRegenerate(trimmedDraft);
      if (result !== false) {
        setIsEditing(false);
        setDraft("");
      }
    } finally {
      setIsSubmittingEdit(false);
    }
  }, [editSubmitDisabled, onEditAndRegenerate, trimmedDraft]);

  return (
    <AIElementMessage
      className={cn("group/conversation-message relative w-full", className)}
      from={isHuman ? "user" : "assistant"}
    >
      <MessageContent
        className={isHuman ? "w-fit" : "w-full"}
        message={message}
        humanText={isHuman ? copyData : undefined}
        isLoading={isLoading}
        threadId={threadId}
        artifactPaths={artifactPaths}
        knowledgeSources={knowledgeSources}
        runId={runId}
        showWorkspaceChanges={showWorkspaceChanges}
        durationSeconds={durationSeconds}
        editState={
          editable && isEditing
            ? {
                draft,
                disabled: isEditPending || isSubmittingEdit,
                submitDisabled: editSubmitDisabled,
                onCancel: cancelEditing,
                onDraftChange: setDraft,
                onSubmit: submitEdit,
              }
            : undefined
        }
      />
      {!isLoading && showCopyButton && (
        <MessageToolbar
          className={cn(
            isHuman
              ? "absolute right-0 -bottom-9 left-0 justify-end"
              : "absolute right-0 bottom-0 left-0",
            // 焦点内:键盘用户按键时看到它。
            "z-20 opacity-0 transition-opacity delay-200 duration-300 group-hover/conversation-message:opacity-100 focus-within:opacity-100",
          )}
          data-testid="message-toolbar"
        >
          <div className="pointer-events-auto flex gap-1">
            <CopyButton clipboardData={copyData} />
            {canEdit && editable && onEditAndRegenerate && !isEditing && (
              <Tooltip content={t.common.editAndRerun}>
                <Button
                  aria-label={t.common.editAndRerun}
                  size="icon-sm"
                  type="button"
                  variant="ghost"
                  disabled={isEditPending || isSubmittingEdit}
                  onClick={startEditing}
                >
                  <PencilIcon className="size-4" />
                </Button>
              </Tooltip>
            )}
            {!canEdit &&
              editLockedByGoal &&
              editable &&
              onEditAndRegenerate &&
              !isEditing && (
                <>
                  <Tooltip content={t.inputBox.goalBar.editLocked}>
                    <Button
                      aria-label={t.common.editAndRerun}
                      aria-disabled="true"
                      aria-describedby={editLockedId}
                      className="aria-disabled:cursor-not-allowed"
                      size="icon-sm"
                      type="button"
                      variant="ghost"
                      data-testid="message-edit-locked"
                    >
                      {/* 只能暗地里装上图标所以焦点圈保持全能 */}
                      <PencilIcon className="size-4 opacity-50" />
                    </Button>
                  </Tooltip>
                  <span id={editLockedId} className="sr-only">
                    {t.inputBox.goalBar.editLocked}
                  </span>
                </>
              )}
            {feedback !== undefined && runId && threadId && (
              <FeedbackButtons
                threadId={threadId}
                runId={runId}
                initialFeedback={feedback}
              />
            )}
          </div>
        </MessageToolbar>
      )}
    </AIElementMessage>
  );
}

/**
 * 自定义处理产物 URL 的图像组件
 */
function MessageImage({
  src,
  alt,
  threadId,
  artifactPaths,
  maxWidth = "90%",
  ...props
}: React.ImgHTMLAttributes<HTMLImageElement> & {
  threadId: string;
  artifactPaths: readonly string[];
  maxWidth?: string;
}) {
  if (!src) return null;

  // `maxWidth` 被内置而不是通过一个 `max-w-[${maxWidth}]`
  // 类: Tailwind's JIT 只生成
  // 它能作为字源符而找到的公用设施，所以一个插入任意值永远不会被放出。
  const imgClassName = cn("overflow-hidden rounded-lg", props.className);
  const imgStyle: React.CSSProperties = { maxWidth, ...props.style };

  if (typeof src !== "string") {
    return (
      <img
        {...props}
        className={imgClassName}
        style={imgStyle}
        src={src}
        alt={alt}
        loading="lazy"
        decoding="async"
      />
    );
  }

  const url = resolveMessageImageURL(src, threadId, artifactPaths);

  return (
    <a href={url} target="_blank" rel="noopener noreferrer">
      <img
        {...props}
        className={imgClassName}
        style={imgStyle}
        src={url}
        alt={alt}
        loading="lazy"
        decoding="async"
      />
    </a>
  );
}

function HumanMessageText({ content }: { content: string }) {
  // 普通消息不订阅技能目录。
  const reference = useMemo(() => parseSlashSkillReference(content), [content]);

  if (!reference) {
    return <div className="break-words whitespace-pre-wrap">{content}</div>;
  }

  return <HumanSlashSkillText content={content} />;
}

function HumanSlashSkillText({ content }: { content: string }) {
  const assignedSkills = useContext(ThreadContext)?.assignedSkills;
  const { skills } = useSkills(assignedSkills === undefined);
  const slashSkill = resolveSlashSkillDisplay(
    content,
    assignedSkills ?? skills,
  );

  if (!slashSkill) {
    return <div className="break-words whitespace-pre-wrap">{content}</div>;
  }

  return (
    <div className="flex max-w-full min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
      <SlashSkillChip name={slashSkill.name} />
      {slashSkill.remainingText && (
        <span className="min-w-0 flex-1 break-words whitespace-pre-wrap">
          {slashSkill.remainingText}
        </span>
      )}
    </div>
  );
}

function MessageContent_({
  className,
  message,
  humanText,
  isLoading = false,
  threadId,
  artifactPaths,
  knowledgeSources = [],
  runId,
  showWorkspaceChanges = false,
  durationSeconds,
  editState,
}: {
  className?: string;
  message: Message;
  humanText?: string;
  isLoading?: boolean;
  threadId: string;
  artifactPaths: readonly string[];
  knowledgeSources?: readonly RetrievalSource[];
  runId?: string;
  showWorkspaceChanges?: boolean;
  durationSeconds?: number;
  editState?: {
    draft: string;
    disabled: boolean;
    submitDisabled: boolean;
    onCancel: () => void;
    onDraftChange: (value: string) => void;
    onSubmit: () => void | Promise<void>;
  };
}) {
  const { t } = useI18n();
  const isHuman = message.type === "human";
  const components = useMemo(
    () => ({
      img: (props: ImgHTMLAttributes<HTMLImageElement>) => (
        <MessageImage
          {...props}
          threadId={threadId}
          artifactPaths={artifactPaths}
          maxWidth="90%"
        />
      ),
      a: createMarkdownLinkComponent(threadId, knowledgeSources),
    }),
    [artifactPaths, threadId, knowledgeSources],
  );

  const rawContent = extractContentFromMessage(message);
  const reasoningContent = extractReasoningContentFromMessage(message);

  const files = useMemo(() => {
    const files = message.additional_kwargs?.files;
    if (!Array.isArray(files) || files.length === 0) {
      if (
        rawContent.includes("<current_uploads>") ||
        rawContent.includes("<uploaded_files>")
      ) {
        // 如果内容包含上传上下文标签， 我们从内容中返回解析后的文件以获取后向兼容性。
        // < uploaded_files > 是对前作#4174历史#4212的只显示相比。
        // 接受权衡(review):一个输入后遗音
        // 拼写的活用户可以编造芯片/隐藏他们自己的
        // 消息文本——只显示和自发，没有后遗音。 年
        // 龄分解后遗音拼写如果有关系，可能是后续。
        return parseUploadedFiles(rawContent);
      }
      return null;
    }
    return files as FileInMessage[];
  }, [message.additional_kwargs?.files, rawContent]);
  const referenceAttachments = useMemo(
    () =>
      readReferenceMessageContexts(message.additional_kwargs).map(
        (context, index) => ({
          id: index,
          context,
        }),
      ),
    [message.additional_kwargs],
  );
  const conversationReferences = useMemo(
    () => readConversationReferences(message.additional_kwargs),
    [message.additional_kwargs],
  );

  const contentToDisplay = humanText ?? rawContent;
  const citationSources = useMemo(
    () =>
      isHuman ? [] : extractCitationSources(contentToDisplay, knowledgeSources),
    [contentToDisplay, isHuman, knowledgeSources],
  );

  const filesList =
    files && files.length > 0 ? (
      <RichFilesList files={files} threadId={threadId} />
    ) : null;

  // 上传状态:模拟 AI 文件上传时显示的消息
  if (message.additional_kwargs?.element === "task") {
    return (
      <AIElementMessageContent className={className}>
        <Task defaultOpen={false}>
          <TaskTrigger title="">
            <div className="text-muted-foreground flex w-full cursor-default items-center gap-2 text-sm select-none">
              <Loader className="size-4" />
              <span>{contentToDisplay}</span>
            </div>
          </TaskTrigger>
        </Task>
      </AIElementMessageContent>
    );
  }

  // 仅说明理由 AI 消息(尚未主要回应内容)
  if (!isHuman && reasoningContent && !rawContent) {
    return (
      <AIElementMessageContent className={className}>
        <MessageReasoning
          isLoading={isLoading}
          durationSeconds={durationSeconds}
        >
          {reasoningContent}
        </MessageReasoning>
      </AIElementMessageContent>
    );
  }

  if (isHuman) {
    // 作曲者输入是纯文本，而不是由Markdown编写。将其分析
    // 为Markdown mangles贴出代码/日志(缩入行
    // 成为代码块,"$...$"跨度变为数学),并让病理学输入通
    // 过标记的递归性块引用语法崩溃页面，从而使其具有逐字记录性。
    return (
      <div
        className={cn(
          "ml-auto flex max-w-full min-w-0 flex-col gap-2",
          className,
        )}
      >
        {referenceAttachments.length > 0 && (
          <ReferenceAttachmentSummary
            className="self-end shadow-none"
            references={referenceAttachments}
            testId="message-reference-attachment"
          />
        )}
        {conversationReferences.length > 0 && (
          <div
            aria-label={t.inputBox.referencedConversations}
            className="flex max-w-full flex-wrap justify-end gap-1"
            data-testid="message-conversation-references"
            role="group"
          >
            {conversationReferences.map((reference) => (
              <ConversationReferenceChip
                href={pathOfThread(reference.threadId, {
                  agent_name: reference.agentName,
                })}
                key={reference.threadId}
                title={reference.title || t.pages.untitled}
              />
            ))}
          </div>
        )}
        {filesList}
        {editState ? (
          <div className="bg-background border-border flex w-full min-w-0 flex-col gap-2 rounded-lg border p-2 shadow-sm">
            <Textarea
              autoFocus
              className="min-h-24 resize-y"
              disabled={editState.disabled}
              value={editState.draft}
              onChange={(event) =>
                editState.onDraftChange(event.currentTarget.value)
              }
              onKeyDown={(event) => {
                if (isIMEComposing(event)) return;
                if (event.key === "Escape") {
                  event.preventDefault();
                  editState.onCancel();
                }
                if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
                  event.preventDefault();
                  void editState.onSubmit();
                }
              }}
            />
            <div className="text-muted-foreground text-xs">
              {t.common.editRerunWarning}
            </div>
            <div className="flex justify-end gap-1">
              <Button
                size="sm"
                type="button"
                variant="ghost"
                disabled={editState.disabled}
                onClick={editState.onCancel}
              >
                <XIcon className="size-3" />
                {t.common.cancel}
              </Button>
              <Button
                size="sm"
                type="button"
                disabled={editState.submitDisabled}
                onClick={() => void editState.onSubmit()}
              >
                <CheckIcon className="size-3" />
                {t.common.updateAndRerun}
              </Button>
            </div>
          </div>
        ) : contentToDisplay ? (
          <AIElementMessageContent className="w-full max-w-full">
            <HumanMessageText content={contentToDisplay} />
          </AIElementMessageContent>
        ) : null}
        <KnowledgeScopeSummary
          additionalKwargs={
            message.additional_kwargs as Record<string, unknown> | undefined
          }
        />
      </div>
    );
  }

  return (
    <AIElementMessageContent className={className}>
      {filesList}
      {reasoningContent && (
        <MessageReasoning
          isLoading={isLoading}
          durationSeconds={durationSeconds}
        >
          {reasoningContent}
        </MessageReasoning>
      )}
      <MessageArtifactPathsContext.Provider value={artifactPaths}>
        <MarkdownContent
          content={contentToDisplay}
          isLoading={isLoading}
          className="my-3"
          components={components}
        />
      </MessageArtifactPathsContext.Provider>
      <CitationSourcesPanel sources={citationSources} />
      <KnowledgeSourcesPanel content={contentToDisplay} />
      {message.type === "ai" && showWorkspaceChanges && (
        <WorkspaceChangeBadge
          threadId={threadId}
          runId={runId}
          disabled={isLoading}
        />
      )}
    </AIElementMessageContent>
  );
}

/**
 * 获取文件扩展名并检查帮助
 */
const getFileExt = (filename: string) =>
  filename.split(".").pop()?.toLowerCase() ?? "";

const FILE_TYPE_MAP: Record<string, string> = {
  json: "JSON",
  csv: "CSV",
  txt: "TXT",
  md: "Markdown",
  py: "Python",
  js: "JavaScript",
  ts: "TypeScript",
  tsx: "TSX",
  jsx: "JSX",
  html: "HTML",
  css: "CSS",
  xml: "XML",
  yaml: "YAML",
  yml: "YAML",
  pdf: "PDF",
  png: "PNG",
  jpg: "JPG",
  jpeg: "JPEG",
  gif: "GIF",
  svg: "SVG",
  zip: "ZIP",
  tar: "TAR",
  gz: "GZ",
};

const IMAGE_EXTENSIONS = ["png", "jpg", "jpeg", "gif", "webp", "svg", "bmp"];

function getFileTypeLabel(filename: string): string {
  const ext = getFileExt(filename);
  return FILE_TYPE_MAP[ext] ?? (ext.toUpperCase() || "FILE");
}

function isImageFile(filename: string): boolean {
  return IMAGE_EXTENSIONS.includes(getFileExt(filename));
}

/**
 * 将字节格式化为可读大小字符串
 */
function formatBytes(bytes: number): string {
  if (bytes === 0) return "—";
  const kb = bytes / 1024;
  if (kb < 1024) return `${kb.toFixed(1)} KB`;
  return `${(kb / 1024).toFixed(1)} MB`;
}

/**
 * 来自 additional_kwargs. files (带有可选上传状态)的文件列表
 */
function RichFilesList({
  files,
  threadId,
}: {
  files: FileInMessage[];
  threadId: string;
}) {
  if (files.length === 0) return null;
  return (
    <div className="mb-2 flex flex-wrap justify-end gap-2">
      {files.map((file, index) => (
        <RichFileCard
          key={`${file.filename}-${index}`}
          file={file}
          threadId={threadId}
        />
      ))}
    </div>
  );
}

/**
 * 处理 FileInMessage 的单张文件卡(支持上传状态)
 */
function RichFileCard({
  file,
  threadId,
}: {
  file: FileInMessage;
  threadId: string;
}) {
  const { t } = useI18n();
  const isUploading = file.status === "uploading";
  const isImage = isImageFile(file.filename);

  if (isUploading) {
    return (
      <div className="bg-background border-border/40 flex max-w-50 min-w-30 flex-col gap-1 rounded-lg border p-3 opacity-60 shadow-sm">
        <div className="flex items-start gap-2">
          <Loader2Icon className="text-muted-foreground mt-0.5 size-4 shrink-0 animate-spin" />
          <span
            className="text-foreground truncate text-sm font-medium"
            title={file.filename}
          >
            {file.filename}
          </span>
        </div>
        <div className="flex items-center justify-between gap-2">
          <Badge
            variant="secondary"
            className="rounded px-1.5 py-0.5 text-[10px] font-normal"
          >
            {getFileTypeLabel(file.filename)}
          </Badge>
          <span className="text-muted-foreground text-[10px]">
            {t.uploads.uploading}
          </span>
        </div>
      </div>
    );
  }

  if (!file.path) return null;

  const fileUrl = resolveArtifactURL(file.path, threadId);

  if (isImage) {
    return (
      <a
        href={fileUrl}
        target="_blank"
        rel="noopener noreferrer"
        className="group border-border/40 relative block overflow-hidden rounded-lg border"
      >
        <img
          src={fileUrl}
          alt={file.filename}
          loading="lazy"
          decoding="async"
          className="h-32 w-auto max-w-60 object-cover transition-transform group-hover:scale-105"
        />
      </a>
    );
  }

  return (
    <div className="bg-background border-border/40 flex max-w-50 min-w-30 flex-col gap-1 rounded-lg border p-3 shadow-sm">
      <div className="flex items-start gap-2">
        <FileIcon className="text-muted-foreground mt-0.5 size-4 shrink-0" />
        <span
          className="text-foreground truncate text-sm font-medium"
          title={file.filename}
        >
          {file.filename}
        </span>
      </div>
      <div className="flex items-center justify-between gap-2">
        <Badge
          variant="secondary"
          className="rounded px-1.5 py-0.5 text-[10px] font-normal"
        >
          {getFileTypeLabel(file.filename)}
        </Badge>
        <span className="text-muted-foreground text-[10px]">
          {formatBytes(file.size)}
        </span>
      </div>
    </div>
  );
}

const MessageContent = memo(MessageContent_);
