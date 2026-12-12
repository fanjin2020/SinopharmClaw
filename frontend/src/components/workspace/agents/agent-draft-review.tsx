import { FileTextIcon } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import type { AgentDraft } from "@/core/agents/draft";
import { useI18n } from "@/core/i18n/hooks";

export function AgentDraftReview({
  draft,
  saving,
  onConfirm,
}: {
  draft: AgentDraft | null;
  saving: boolean;
  onConfirm: (draft: AgentDraft) => void;
}) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  return (
    <Dialog
      open={Boolean(draft) && open}
      onOpenChange={(next) => !saving && setOpen(next)}
    >
      <DialogTrigger asChild>
        <Button variant="outline" disabled={!draft || saving}>
          <FileTextIcon className="size-4" />
          {t.agents.draftPreview}
        </Button>
      </DialogTrigger>
      {draft ? (
        <DialogContent
          className="flex max-h-[90dvh] flex-col sm:max-w-2xl"
          showCloseButton={!saving}
        >
          <DialogHeader>
            <DialogTitle>{t.agents.draftPreview}</DialogTitle>
            <DialogDescription>{t.agents.draftPreviewHint}</DialogDescription>
          </DialogHeader>
          <dl className="min-h-0 space-y-4 overflow-y-auto pe-2 text-sm">
            <div>
              <dt className="text-muted-foreground">
                {t.agents.settingsDisplayName}
              </dt>
              <dd className="font-medium wrap-break-word">
                {draft.display_name}
              </dd>
            </div>
            <div>
              <dt className="text-muted-foreground">
                {t.agents.draftDescription}
              </dt>
              <dd className="wrap-break-word whitespace-pre-wrap">
                {draft.description}
              </dd>
            </div>
            <div>
              <dt className="text-muted-foreground">
                {t.agents.draftInstructions}
              </dt>
              <dd className="bg-muted/50 mt-1 rounded-md p-3 wrap-break-word whitespace-pre-wrap">
                {draft.soul}
              </dd>
            </div>
          </dl>
          <DialogFooter className="shrink-0">
            <DialogClose asChild>
              <Button variant="outline" disabled={saving}>
                {t.agents.draftKeepEditing}
              </Button>
            </DialogClose>
            <Button onClick={() => onConfirm(draft)} disabled={saving}>
              {saving ? t.agents.creating : t.agents.draftConfirm}
            </Button>
          </DialogFooter>
        </DialogContent>
      ) : null}
    </Dialog>
  );
}
