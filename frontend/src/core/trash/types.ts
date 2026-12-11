import type { ProjectDocument } from "../projects/types";

/**
 * 当文档被丢弃时( spec §6.1) 写出源头快照: 显示标签并加上恢复目标提示
 * ``POST /api/trash/documents/{id}/restore``。
 */
export type TrashOrigin = {
  project_id: string;
  project_name: string;
};

/** 以 ``GET /api/trash/documents`` 返回的一行被倒置的货架。 */
export type TrashDocument = ProjectDocument & {
  trashed_at: string;
  trash_origin: TrashOrigin | null;
};

/**
 * 还原结果(spec §8.2): ``merged``
 * 指目标已经有一个内容相同的活行。
 * ``document`` 然后是活行活行，而不是被删除的倒行。
 */
export type RestoreOutcome = "restored" | "merged";

export type RestoreDocumentResult = {
  outcome: RestoreOutcome;
  document: ProjectDocument;
};

/**
 * ``POST /api/trash/purge``
 * (空垃圾)的结果:永久删除了多少被倒垃圾的文件。
 */
export type EmptyTrashResult = {
  purged: number;
};
