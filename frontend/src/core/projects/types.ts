export type ProjectStatus = "active" | "archived";

export type ProjectPresentation = {
  icon?: string;
  color?: string;
};

export type Project = {
  id: string;
  name: string;
  instructions: string;
  presentation: ProjectPresentation;
  status: ProjectStatus;
  created_at: string;
  updated_at: string;
};

export type ProjectCreateInput = {
  name: string;
  instructions?: string;
  presentation?: ProjectPresentation;
};

export type ProjectPatchInput = {
  name?: string;
  instructions?: string;
  presentation?: ProjectPresentation;
};

/**
 * A 会话行由 ``GET /api/projects/{id}/threads``
 * 回: 会话元数据店的搜索形状 ``metadata`` 所携带
 * ``deerflow_project_id``; ``display_name`` 所携带的是铁丝头。
 */
export type ProjectThread = {
  thread_id: string;
  display_name?: string | null;
  metadata?: Record<string, unknown> | null;
  created_at?: string;
  updated_at?: string;
};

export type ProjectDocumentSourceKind = "upload" | "output";

/**
 * 工程文件返回的一行活性架列 API ``ProjectDocumentResponse``,
 * spec § 6.5. 内部列 ``user_id``,
 * ``stored_relpath``,倒数字段) 永不离开服务器。
 */
export type ProjectDocument = {
  id: string;
  name: string;
  size_bytes: number;
  sha256: string;
  /**
   * 读取时完整性 (§11): true 当行的原字节缺失或大
   * 小相匹配时。 roperitative at list
   * compare- 该行显示内容缺失的徽章而没有任何预览探测。
   */
  content_missing: boolean;
  source_thread_id: string | null;
  source_kind: ProjectDocumentSourceKind | null;
  source_name: string | null;
  created_at: string;
  updated_at: string;
  /** 最佳效果 LLM - 生成一行描述。 null 缺席时。 */
  summary?: string | null;
};

/**
 * 体 ``POST /api/projects/{id}/documents/from-thread`` (第6.5段):
 * ``name`` 定位源文件在会话， ``shelf_name``
 * 是架上可选的显示名(默认为 ``name`` ).
 */
export type PromoteThreadFileInput = {
  thread_id: string;
  kind: ProjectDocumentSourceKind;
  name: string;
  shelf_name?: string;
};

/**
 * 成果 ``POST …/documents/{document_id}/attach-to-thread/{thread_id}``:
 * 被摄入会话上传作曲者会加入到其附件列表中。
 */
export type AttachProjectDocumentResult = {
  /** 用于解开拾取者选择的客户代号出处。 */
  source_document_id?: string;
  source_project_id?: string;
  filename: string;
  size_bytes: number;
  virtual_path: string;
  artifact_url: string;
};

/** 对话文件视图中一个成员会话内部的文件条目。 */
export type ProjectThreadFile = {
  kind: ProjectDocumentSourceKind;
  name: string;
  size_bytes: number;
  modified_at: string;
  artifact_url: string;
};

/** 对话文件视图(spec §7.4)的一个成员行走组。 */
export type ProjectThreadFileGroup = {
  thread_id: string;
  /**
   * 成员会话的头衔，铁丝网上可不写作" ``ProjectThread``:
   * 元行会话开始为 ``null``,由标题生成来填充。
   */
  display_name?: string | null;
  updated_at: string;
  files: ProjectThreadFile[];
  /** True 当会话的档案被按要求剪去时" file_limit. */
  truncated: boolean;
};
