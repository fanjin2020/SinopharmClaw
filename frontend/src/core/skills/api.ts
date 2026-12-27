import { gatewayFetch } from "@/core/api/gateway-request";

import type { Skill, SkillLoadDiagnostic } from "./type";

// 将它与 `_MAX_SKILL_ARCHIVE_UPLOAD_BYTES` 中的
// `backend/app/gateway/routers/skills.py` 锁定在一起;nginx
// 和Ingress允许101个MiB这样多段的帧相匹配，与同一个100个MiB存档限制相接。
export const MAX_SKILL_ARCHIVE_UPLOAD_BYTES = 100 * 1024 * 1024;

export interface SkillSecurityFinding {
  rule_id: string;
  severity: string;
  file: string | null;
  line: number | null;
  message: string;
  remediation: string | null;
}

export class SkillRequestError extends Error {
  readonly status: number;
  readonly skillName?: string;
  readonly findings: SkillSecurityFinding[];

  constructor(
    status: number,
    message: string,
    options: {
      skillName?: string;
      findings?: SkillSecurityFinding[];
    } = {},
  ) {
    super(message);
    this.name = "SkillRequestError";
    this.status = status;
    this.skillName = options.skillName;
    this.findings = options.findings ?? [];
  }

  get isAdminRequired(): boolean {
    return this.status === 403;
  }
}

interface SkillErrorDetail {
  message: string;
  skillName?: string;
  findings: SkillSecurityFinding[];
}

function parseSecurityFindings(value: unknown): SkillSecurityFinding[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((candidate) => {
    if (typeof candidate !== "object" || candidate === null) return [];
    const finding = candidate as Record<string, unknown>;
    if (
      typeof finding.rule_id !== "string" ||
      typeof finding.severity !== "string" ||
      typeof finding.message !== "string"
    ) {
      return [];
    }
    return [
      {
        rule_id: finding.rule_id,
        severity: finding.severity,
        file: typeof finding.file === "string" ? finding.file : null,
        line: typeof finding.line === "number" ? finding.line : null,
        message: finding.message,
        remediation:
          typeof finding.remediation === "string" ? finding.remediation : null,
      },
    ];
  });
}

export function formatSkillSecurityFindings(
  findings: SkillSecurityFinding[],
): string {
  const lines = findings.slice(0, 3).map((finding) => {
    const location = finding.file
      ? `${finding.file}${finding.line === null ? "" : `:${finding.line}`}`
      : finding.line === null
        ? "archive"
        : `archive:${finding.line}`;
    return `${finding.severity} ${finding.rule_id} · ${location}: ${finding.message}${finding.remediation ? ` ${finding.remediation}` : ""}`;
  });
  const omittedCount = findings.length - lines.length;
  if (omittedCount > 0) {
    lines.push(`... and ${omittedCount} more`);
  }
  return lines.join("\n");
}

async function readErrorDetail(response: Response): Promise<SkillErrorDetail> {
  const data = (await response.json().catch(() => ({}))) as {
    detail?:
      | string
      | {
          message?: unknown;
          skill_name?: unknown;
          findings?: unknown;
        };
  };
  if (typeof data.detail === "string") {
    return { message: data.detail, findings: [] };
  }
  if (typeof data.detail?.message === "string") {
    return {
      message: data.detail.message,
      skillName:
        typeof data.detail.skill_name === "string"
          ? data.detail.skill_name
          : undefined,
      findings: parseSecurityFindings(data.detail.findings),
    };
  }
  return {
    message: `HTTP ${response.status}${response.statusText ? `: ${response.statusText}` : ""}`,
    findings: [],
  };
}

export async function loadSkillDiagnostics(
  signal?: AbortSignal,
): Promise<SkillLoadDiagnostic[]> {
  const response = await gatewayFetch("/api/skills/diagnostics/custom", {
    signal,
    cache: "no-store",
  });
  if (!response.ok) {
    const detail = await readErrorDetail(response);
    throw new SkillRequestError(response.status, detail.message, detail);
  }
  const data = (await response.json()) as {
    diagnostics: SkillLoadDiagnostic[];
  };
  return data.diagnostics;
}

export async function reloadSkills(): Promise<void> {
  const response = await gatewayFetch("/api/skills/reload", {
    method: "POST",
  });
  if (!response.ok) {
    const detail = await readErrorDetail(response);
    throw new SkillRequestError(response.status, detail.message, detail);
  }
}

export interface SkillHistorySnapshot {
  current_content: string;
  revision: string;
  history: Array<{
    ts?: string;
    action?: string;
    file_path?: string;
    prev_content?: string | null;
    scanner?: { decision?: string };
  }>;
}

export async function loadSkillHistory(name: string, signal: AbortSignal) {
  const response = await gatewayFetch(
    "/api/skills/custom/{skill_name}/history",
    { signal, cache: "no-store" },
    { skill_name: name },
  );
  if (!response.ok) {
    const detail = await readErrorDetail(response);
    throw new SkillRequestError(response.status, detail.message, detail);
  }
  const result = (await response.json()) as SkillHistorySnapshot;
  // 历史弹窗只管理当前可见的个人技能。缺少预览版本时禁止提交。
  if (
    typeof result.current_content !== "string" ||
    !result.revision ||
    !Array.isArray(result.history)
  )
    throw new SkillRequestError(404, "History unavailable");
  return result;
}

export async function rollbackCustomSkill(
  name: string,
  historyIndex: number,
  revision: string,
  signal: AbortSignal,
) {
  const response = await gatewayFetch(
    "/api/skills/custom/{skill_name}/rollback",
    {
      method: "POST",
      signal,
      cache: "no-store",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        history_index: historyIndex,
        expected_revision: revision,
      }),
    },
    { skill_name: name },
  );
  if (!response.ok) {
    const detail = await readErrorDetail(response);
    throw new SkillRequestError(response.status, detail.message, detail);
  }
}

export async function deleteCustomSkill(name: string): Promise<void> {
  const response = await gatewayFetch(
    "/api/skills/custom/{skill_name}",
    { method: "DELETE" },
    { skill_name: name },
  );
  if (!response.ok) {
    const detail = await readErrorDetail(response);
    throw new SkillRequestError(response.status, detail.message, detail);
  }
  const result = (await response.json()) as { success?: boolean };
  if (!result.success)
    throw new SkillRequestError(response.status, "删除技能失败");
}

export async function loadSkills() {
  const skills = await gatewayFetch("/api/skills", undefined);
  if (!skills.ok) {
    const detail = await readErrorDetail(skills);
    throw new SkillRequestError(skills.status, detail.message, detail);
  }
  const json = await skills.json();
  return json.skills as Skill[];
}

export async function enableSkill(skillName: string, enabled: boolean) {
  const response = await gatewayFetch(
    "/api/skills/{skill_name}",
    {
      method: "PUT",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        enabled,
      }),
    },
    { skill_name: skillName },
  );
  if (!response.ok) {
    const detail = await readErrorDetail(response);
    throw new SkillRequestError(response.status, detail.message, detail);
  }
  return response.json();
}

export interface InstallSkillRequest {
  thread_id: string;
  path: string;
}

export interface InstallSkillResponse {
  success: boolean;
  skill_name: string;
  message: string;
}

export async function installSkill(
  request: InstallSkillRequest,
): Promise<InstallSkillResponse> {
  const response = await gatewayFetch("/api/skills/install", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify(request),
  });

  if (!response.ok) {
    const detail = await readErrorDetail(response);
    // 表面授权失败，所以调用方可以显示一个只管理提示而不是一个通用的失败。
    if (response.status === 403) {
      throw new SkillRequestError(response.status, detail.message, detail);
    }
    // 其他 HTTP 出错保留了已存在的软失败合同。
    return {
      success: false,
      skill_name: "",
      message: detail.message,
    };
  }

  return response.json();
}

export async function uploadSkillArchive(
  archive: File,
): Promise<InstallSkillResponse> {
  const formData = new FormData();
  formData.append("archive", archive);

  const response = await gatewayFetch("/api/skills/install/upload", {
    method: "POST",
    body: formData,
  });

  if (!response.ok) {
    const detail = await readErrorDetail(response);
    if (
      response.status === 403 ||
      response.status === 413 ||
      detail.findings.length > 0
    ) {
      throw new SkillRequestError(response.status, detail.message, detail);
    }
    return {
      success: false,
      skill_name: "",
      message: detail.message,
    };
  }

  return response.json();
}
