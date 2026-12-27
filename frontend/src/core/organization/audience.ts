import { useQuery } from "@tanstack/react-query";
import { z } from "zod";

import { userSchema } from "@/core/auth/types";

import { directoryApi, type ApplicationOption, type Unit } from "./directory";

export type Audience = {
  user_ids: string[];
  company_ids?: string[];
  all_members?: boolean;
};

export function audienceDelta(before: Audience | undefined, after: Audience) {
  const previous = new Set(before?.user_ids);
  const next = new Set(after.user_ids);
  const oldUnits = new Set(before?.company_ids);
  const units = new Set(after.company_ids);
  return {
    add_users: [...next].filter((id) => !previous.has(id)),
    remove_users: [...previous].filter((id) => !next.has(id)),
    add_departments: [...units].filter((id) => !oldUnits.has(id)),
    remove_departments: [...oldUnits].filter((id) => !units.has(id)),
  };
}

const accounts = z.array(
  userSchema.extend({
    psnname: z.string().nullish(),
    psncode: z.string().nullish(),
  }),
);

export type AccountOptions = {
  units: Unit[];
  applications: ApplicationOption[];
  roles: { id: string; name: string; app_id: string }[];
};

export function useAccountSearch(
  viewer: string | undefined,
  filters: {
    offset: number;
    q: string;
    department_id?: string;
    department_kind?: string;
    descendants?: boolean;
    app_id?: string;
    role_id?: string;
    binding?: string;
    selected?: string[];
  },
) {
  return useQuery({
    queryKey: ["admin-users", viewer, "search", filters],
    enabled: !!viewer,
    retry: false,
    queryFn: async ({ signal }) => {
      const result = await directoryApi<
        AccountOptions & { items: unknown; has_more: boolean }
      >("directory/search", "POST", { ...filters, limit: 50 }, signal);
      return { ...result, items: accounts.parse(result.items) };
    },
  });
}
