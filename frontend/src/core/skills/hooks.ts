import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { enableSkill, SkillRequestError, uploadSkillArchive } from "./api";
import { refreshSkillViews } from "./refresh";

import { loadSkills } from ".";

export function useSkills(enabled = true) {
  const { data, isLoading, isFetching, error, refetch } = useQuery({
    queryKey: ["skills"],
    queryFn: () => loadSkills(),
    enabled,
    retry: (count, err) => !(err instanceof SkillRequestError) && count < 3,
  });
  return {
    skills: data ?? [],
    isLoading,
    isFetching: enabled && isFetching,
    error: enabled ? error : null,
    refetch,
  };
}

export function useEnableSkill() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({
      skillName,
      enabled,
    }: {
      skillName: string;
      enabled: boolean;
    }) => {
      await enableSkill(skillName, enabled);
    },
    onSuccess: () => {
      return refreshSkillViews(queryClient);
    },
  });
}

export function useUploadSkillArchive() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: uploadSkillArchive,
    onSuccess: (result) => {
      if (result.success) {
        return refreshSkillViews(queryClient);
      }
    },
  });
}
