import type { SetStateAction } from "react";
import { useCallback, useEffect, useRef, useState } from "react";

import type { AttachProjectDocumentResult } from "./types";

/**
 * 附加到线的交叉路由交接( spec §9)
 * :工程页面的文档分接分接*完成* 附加在
 * 此， 并导航目标会话。 作曲者将文件显示
 * 为已加载附件。 交接只携带过服务器确认的摄
 * 取结果—— 绝不是飞行中上传的—— 所以
 * 作曲家只收到一个已完成的附加，只收录于成功。
 *
 * 所上演的集是一首每行待读 LIST,持
 * 续到消息实际发送或芯片被明确去除时为止:
 *
 * - 将第二个文档附加到列表中(重新附加同
 *   一文档可以刷新其条目),因此在附件
 *   之间返回工程页面不能丢弃更早的附件。
 * - 上载作曲家只读 * 列表——在上载时没有消耗任何东
 *   西，所以在提交前重新装入或重载会保留出每一个芯片。
 * - ``setAttachments`` 通过每个更改来写，
 *   提交会使其寄入的 ``onSent`` 回调中条目退
 *   役，回调中只有发送后(上传后)才放出火花，所以一个失败上
 *   传会保存芯片，在上传期间所播放的文档会保存到下一封信。
 *
 * sessionStorage (不是模块记忆)
 * ,所以待定的列表也活了目标会话的一整页负载。
 */
const STORAGE_KEY_PREFIX = "deerflow.project-attachment.";

function storageKey(threadId: string): string {
  return `${STORAGE_KEY_PREFIX}${threadId}`;
}

function safeSessionStorage(): Storage | null {
  try {
    return typeof window === "undefined" ? null : window.sessionStorage;
  } catch {
    // 存储可以不可用( privace 模式， 有沙盒
    // 框)。 交接是最佳的 —— 贬低到仅包含内存状态。
    return null;
  }
}

function isAttachment(value: unknown): value is AttachProjectDocumentResult {
  return (
    value !== null &&
    typeof value === "object" &&
    "filename" in value &&
    "virtual_path" in value &&
    typeof (value as AttachProjectDocumentResult).filename === "string" &&
    typeof (value as AttachProjectDocumentResult).virtual_path === "string"
  );
}

/**
 * 第一阶段线程确认附件， 并附在待处理的列表会话
 * 上。 重置同一文档( 相同 ``virtual_path``
 * ) 将更新其条目而不是复制。
 */
export function stageProjectAttachment(
  threadId: string,
  attachment: AttachProjectDocumentResult,
): void {
  const storage = safeSessionStorage();
  if (!storage) {
    return;
  }
  const pending = readProjectAttachments(threadId).filter(
    (candidate) => candidate.virtual_path !== attachment.virtual_path,
  );
  storage.setItem(
    storageKey(threadId),
    JSON.stringify([...pending, attachment]),
  );
}

/**
 * 读取 a 会话的待取附件 ** 不消耗这些附件 **.
 * 已丢弃了腐败的有效载荷。 将预列表单对象请求数据形状读
 * 取为单元素列表，这样会场升级后就可以保留所上架的芯片。
 */
export function readProjectAttachments(
  threadId: string,
): AttachProjectDocumentResult[] {
  const storage = safeSessionStorage();
  if (!storage) {
    return [];
  }
  const raw = storage.getItem(storageKey(threadId));
  if (raw === null) {
    return [];
  }
  try {
    const parsed = JSON.parse(raw) as unknown;
    if (Array.isArray(parsed)) {
      return parsed.filter(isAttachment);
    }
    if (isAttachment(parsed)) {
      return [parsed];
    }
  } catch {
    // 腐败请求数据:放弃。
  }
  storage.removeItem(storageKey(threadId));
  return [];
}

/**
 * 从 a 中丢弃给定的附件会话正在等待列表，
 * 保留任何阶段。 对于在其作曲者已卸载或移
 * 动到另一个会话:发送文件只载有它所捕获的东
 * 西，因此，文件附于会话接下来的讯息必须留下
 */
export function retireProjectAttachments(
  threadId: string,
  sent: readonly AttachProjectDocumentResult[],
): void {
  const storage = safeSessionStorage();
  if (!storage) {
    return;
  }
  const sentPaths = new Set(sent.map((attachment) => attachment.virtual_path));
  const remaining = readProjectAttachments(threadId).filter(
    (attachment) => !sentPaths.has(attachment.virtual_path),
  );
  if (remaining.length === 0) {
    storage.removeItem(storageKey(threadId));
  } else {
    storage.setItem(storageKey(threadId), JSON.stringify(remaining));
  }
}

/**
 * 由挂载作曲家所持有的会话"待取附件".
 *
 * 列表从挂载和每会话个变化上被载入，每个变
 * 换都立即被回写，因此卸载(导航到项目页面，
 * 再装入)永远不会丢失一个待发芯片。 严格
 * 模式效应重放重放同一列表，并重新应用同一
 * 状态——没有再有消耗步骤可以错误地重放。
 *
 * 返回的设置器接受与 ``useState``
 * 相同的值或更新器形状，并且每会话稳定。
 */
export function useStagedProjectAttachments(threadId: string) {
  const [attachments, setAttachmentsState] = useState<
    AttachProjectDocumentResult[]
  >([]);
  const pendingRef = useRef<AttachProjectDocumentResult[]>([]);

  useEffect(() => {
    const pending = readProjectAttachments(threadId);
    pendingRef.current = pending;
    setAttachmentsState(pending);
  }, [threadId]);

  const setAttachments = useCallback(
    (value: SetStateAction<AttachProjectDocumentResult[]>) => {
      const next =
        typeof value === "function" ? value(pendingRef.current) : value;
      pendingRef.current = next;
      const storage = safeSessionStorage();
      if (storage) {
        if (next.length === 0) {
          storage.removeItem(storageKey(threadId));
        } else {
          storage.setItem(storageKey(threadId), JSON.stringify(next));
        }
      }
      setAttachmentsState(next);
    },
    [threadId],
  );

  return [attachments, setAttachments] as const;
}
