import { z } from "zod";

import { throwGatewayApiError } from "@/core/api/errors";
import { fetch } from "@/core/api/fetcher";
import { getBackendBaseURL } from "@/core/config";

const sourceSchema = z.object({
  id: z.string(),
  name: z.string(),
  kind: z.enum(["system", "postgresql"]),
  registered: z.boolean().default(true),
  engine: z.string().nullish(),
  host: z.string().nullable(),
  database: z.string().nullable(),
});

const companySchema = z.object({
  id: z.string(),
  code: z.string(),
  name: z.string(),
  active: z.boolean(),
  parent_id: z.string().nullish(),
});

const grantSchema = z.object({
  company_unit_id: z.string(),
  include_descendants: z.boolean(),
  valid_until: z.string().nullish(),
});

const grantsSchema = z.object({
  grants: z.array(grantSchema),
  revision: z.number().int().nonnegative().optional(),
});

export type CompanyGrant = z.infer<typeof grantSchema>;
export type DatabaseSource = z.infer<typeof sourceSchema>;

export function formatDatabaseSourceName(
  source: DatabaseSource,
  systemLabel: string,
) {
  if (source.kind !== "system") return source.name;
  return source.engine === "sqlite" ? `${systemLabel} (SQLite)` : systemLabel;
}

export interface DatabaseConnection {
  name: string;
  host: string;
  port: number;
  database: string;
  db_schema: string;
  organization_view: string;
  personnel_view: string;
  username: string;
  password: string;
  tls: boolean;
}

export const DATABASE_SOURCE_QUERY_KEY = ["database-sources"] as const;

async function request(path = "", init?: RequestInit): Promise<unknown> {
  const response = await fetch(
    `${getBackendBaseURL()}/api/v1/admin/database-sources${path}`,
    init,
  );
  if (!response.ok) {
    await throwGatewayApiError(response, "Database source request failed");
  }
  return response.json();
}

function mutation(method: "POST" | "PUT", body: object): RequestInit {
  return {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  };
}

export async function loadDatabaseSources(signal?: AbortSignal) {
  return z.array(sourceSchema).parse(await request("", { signal }));
}

export async function verifySystemDatabaseSource() {
  return sourceSchema.parse(await request("/system-hr/verify"));
}

export async function saveSystemDatabaseSource() {
  return sourceSchema.parse(await request("/system-hr", { method: "PUT" }));
}

export async function addDatabaseSource(connection: DatabaseConnection) {
  return sourceSchema.parse(await request("", mutation("POST", connection)));
}

export async function loadGrantCompanies(signal?: AbortSignal) {
  return z
    .array(companySchema)
    .parse(await request("/authorization/companies", { signal }));
}

export async function loadCompanyGrants(userId: string, signal?: AbortSignal) {
  const result = await request(
    `/authorization/users/${encodeURIComponent(userId)}`,
    { signal },
  );
  return grantsSchema.parse(result);
}

export async function saveCompanyGrants(
  userId: string,
  grants: CompanyGrant[],
  revision?: number,
) {
  const result = await request(
    `/authorization/users/${encodeURIComponent(userId)}`,
    mutation("PUT", { grants, revision }),
  );
  return grantsSchema.parse(result);
}
