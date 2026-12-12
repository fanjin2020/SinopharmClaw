import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
  DialogFooter,
} from "@/components/ui/dialog";
import { useI18n } from "@/core/i18n/hooks";
import { deleteCustomSkill, SkillRequestError } from "@/core/skills/api";
import { refreshSkillViews } from "@/core/skills/refresh";
import type { Skill } from "@/core/skills/type";

export function canDeleteSkill(
  skill: Pick<Skill, "category" | "editable">,
  admin: boolean,
  readOnly: boolean,
) {
  return admin && !readOnly && skill.category === "custom" && skill.editable;
}

export function SkillDeleteDialog({
  name,
  userId,
  onClose,
}: {
  name: string;
  userId: string;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const copy = t.settings.skills;
  const client = useQueryClient();
  const remove = useMutation({
    mutationFn: () => deleteCustomSkill(name),
    retry: false,
    onSuccess: () => {
      toast.success(copy.deleteSuccess);
      onClose();
    },
    onError: (error) => {
      if (error instanceof SkillRequestError && error.status === 404) {
        toast.error(copy.deleteMissing);
        onClose();
      } else toast.error(copy.deleteFailed);
    },
    // 也处理其他窗口已删除、提交成功但响应丢失等场景。
    onSettled: () =>
      Promise.all([
        refreshSkillViews(client),
        client.invalidateQueries({ queryKey: ["skill-diagnostics", userId] }),
      ]),
  });
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !remove.isPending) onClose();
      }}
    >
      <DialogContent showCloseButton={!remove.isPending}>
        <DialogHeader>
          <DialogTitle>{copy.deleteTitle}</DialogTitle>
          <DialogDescription>
            <strong className="text-foreground mb-2 block break-all">
              {name}
            </strong>
            {copy.deleteHint}
          </DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button
            type="button"
            variant="outline"
            disabled={remove.isPending}
            onClick={onClose}
          >
            {t.common.cancel}
          </Button>
          <Button
            type="button"
            variant="destructive"
            disabled={remove.isPending}
            onClick={() => remove.mutate()}
          >
            {copy.deleteConfirm}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
