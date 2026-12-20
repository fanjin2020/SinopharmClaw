import { z } from "zod";

import { throwGatewayApiError } from "@/core/api/errors";
import { fetch } from "@/core/api/fetcher";
import { getBackendBaseURL } from "@/core/config";

const organizationNodeSchema = z.object({
  id: z.string(),
  kind: z.enum(["company", "department"]),
  code: z.string(),
  name: z.string(),
  set_id: z.string().nullable(),
  active: z.boolean(),
  has_children: z.boolean(),
});

const organizationPageSchema = z.object({
  items: z.array(organizationNodeSchema),
  next_offset: z.number().int().nonnegative().nullable(),
});

const directoryEntrySchema = organizationNodeSchema
  .omit({ kind: true, has_children: true })
  .extend({
    parent_name: z.string().nullable(),
    company_name: z.string().nullable(),
  });

const directoryPageSchema = organizationPageSchema.extend({
  items: z.array(directoryEntrySchema),
});

export const organizationImportSchema = z.object({
  companies: z.array(z.unknown()).min(1),
  departments: z.array(z.unknown()).optional(),
});

const importResultSchema = z.object({
  companies: z.number().int().nonnegative(),
  departments: z.number().int().nonnegative(),
});

const sourceFieldSchema = z.object({
  name: z.string(),
  label: z.string(),
  source_type: z.enum(["VARCHAR2", "INT", "NUMBER", "TIMESTAMP"]),
  length: z.number().int().nonnegative().nullable(),
  group: z.enum(["basic", "detail", "source", "extension"]),
  required: z.boolean(),
  identity: z.boolean(),
});

const recordSchema = z.object({
  id: z.string(),
  fields: z.record(z.string(), z.union([z.string(), z.number(), z.null()])),
});

export const ORGANIZATION_QUERY_KEY = "organization";
export const DIRECTORY_PAGE_SIZE = 50;
export type OrganizationNode = z.infer<typeof organizationNodeSchema>;
export type OrganizationKind = OrganizationNode["kind"];
export type OrganizationSourceField = z.infer<typeof sourceFieldSchema>;
export type OrganizationRecord = z.infer<typeof recordSchema>;
export type OrganizationRecordInput = Record<string, string | null>;

export async function requestOrganization(path: string, init?: RequestInit) {
  const response = await fetch(
    `${getBackendBaseURL()}/api/v1/admin/organization${path}`,
    init,
  );
  if (!response.ok)
    await throwGatewayApiError(response, "Organization request failed");
  if (response.status === 204) return null;
  return response.json() as Promise<unknown>;
}

export async function loadOrganizationUnits(
  parentId: string | null,
  offset: number,
  signal?: AbortSignal,
) {
  const query = new URLSearchParams({
    offset: String(offset),
    departments_only: "true",
  });
  if (parentId) query.set("parent_id", parentId);
  return organizationPageSchema.parse(
    await requestOrganization(`/units?${query}`, { signal }),
  );
}

export async function loadOrganizationDirectory(
  kind: OrganizationKind,
  q: string,
  offset: number,
  signal?: AbortSignal,
  departmentId?: string,
) {
  const query = new URLSearchParams({
    kind,
    q,
    offset: String(offset),
    limit: String(DIRECTORY_PAGE_SIZE),
  });
  if (departmentId) query.set("department_id", departmentId);
  return directoryPageSchema.parse(
    await requestOrganization(`/directory?${query}`, { signal }),
  );
}

export async function importOrganization(source: string) {
  return importResultSchema.parse(
    await requestOrganization("/import", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: source,
    }),
  );
}

export async function loadOrganizationFields(
  kind: OrganizationKind,
  signal?: AbortSignal,
) {
  return z
    .array(sourceFieldSchema)
    .parse(await requestOrganization(`/fields/${kind}`, { signal }));
}

function recordPath(kind: OrganizationKind, id?: string) {
  return `/records/${kind}${id ? `/${encodeURIComponent(id)}` : ""}`;
}

export async function loadOrganizationRecord(
  kind: OrganizationKind,
  id: string,
  signal?: AbortSignal,
) {
  return recordSchema.parse(
    await requestOrganization(recordPath(kind, id), { signal }),
  );
}

export async function saveOrganizationRecord(
  kind: OrganizationKind,
  fields: OrganizationRecordInput,
  id?: string,
) {
  return recordSchema.parse(
    await requestOrganization(recordPath(kind, id), {
      method: id ? "PATCH" : "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(fields),
    }),
  );
}

export async function deleteOrganizationRecord(
  kind: OrganizationKind,
  id: string,
) {
  await requestOrganization(recordPath(kind, id), { method: "DELETE" });
}
