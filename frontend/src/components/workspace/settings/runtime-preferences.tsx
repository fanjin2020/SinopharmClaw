"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { SlidersHorizontalIcon } from "lucide-react";
import { useId, useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { useAuth } from "@/core/auth/AuthProvider";
import { useI18n } from "@/core/i18n/hooks";
import {
  getRuntimePreferences,
  runtimePreferencesKey,
  saveRuntimePreferences,
  type RuntimePreferences,
  type RuntimePreferencesResult,
} from "@/core/settings/runtime-preferences";

type Section = "run" | "skills" | "chat";
type PreferenceName = keyof RuntimePreferences;

export function RuntimePreferencesForm({ section }: { section: Section }) {
  const { user } = useAuth();
  const { t } = useI18n();

  return user ? (
    <RuntimePreferencesEditor
      key={user.id}
      section={section}
      userId={user.id}
    />
  ) : (
    <p className="text-muted-foreground text-sm">
      {t.runtimePreferences.signIn}
    </p>
  );
}

function RuntimePreferencesEditor({
  section,
  userId,
}: {
  section: Section;
  userId: string;
}) {
  const { t } = useI18n();
  const copy = t.runtimePreferences;
  const id = useId();
  const queryClient = useQueryClient();
  const queryKey = runtimePreferencesKey(userId);
  const query = useQuery({
    queryKey,
    queryFn: () => getRuntimePreferences(userId),
  });
  const [draft, setDraft] = useState<Partial<Record<PreferenceName, string>>>(
    {},
  );
  const [invalid, setInvalid] = useState<PreferenceName | null>(null);
  const save = useMutation({
    mutationFn: (updates: Partial<RuntimePreferences>) =>
      saveRuntimePreferences(userId, updates),
    onSuccess: (_, updates) => {
      queryClient.setQueryData<RuntimePreferencesResult>(queryKey, (current) =>
        current
          ? { ...current, settings: { ...current.settings, ...updates } }
          : current,
      );
      setDraft({});
      toast.success(copy.saved);
    },
    onError: () => toast.error(copy.saveFailed),
  });

  if (query.isPending)
    return (
      <p role="status" className="text-sm">
        {copy.loading}
      </p>
    );
  if (!query.data) {
    return (
      <div className="space-y-3 text-sm">
        <p role="alert">{copy.loadFailed}</p>
        <Button
          type="button"
          variant="outline"
          onClick={() => void query.refetch()}
        >
          {copy.retry}
        </Button>
      </div>
    );
  }

  const { settings, limits } = query.data;
  const fields: {
    name: PreferenceName;
    min: number;
    max: number;
    placeholder: string;
  }[] =
    section === "run"
      ? [
          {
            name: "run_max_steps",
            min: 1,
            max: limits.max_steps,
            placeholder: String(limits.default_steps),
          },
          {
            name: "run_timeout_seconds",
            min: 1,
            max: limits.max_timeout_seconds,
            placeholder: copy.defaultValue,
          },
        ]
      : section === "skills"
        ? [
            {
              name: "skill_context_kib",
              min: 1,
              max: limits.max_skill_context_kib,
              placeholder: copy.defaultValue,
            },
          ]
        : [
            {
              name: "chat_history_turns",
              min: 0,
              max: limits.max_history_turns,
              placeholder: copy.defaultValue,
            },
          ];

  function submit() {
    const updates: Partial<RuntimePreferences> = {};
    for (const { name, min, max } of fields) {
      const value = draft[name]?.trim();
      if (value === undefined) continue;
      if (value === "") {
        updates[name] = null;
        continue;
      }
      const number = Number(value);
      if (
        !/^\d+$/.test(value) ||
        !Number.isSafeInteger(number) ||
        number < min ||
        number > max
      ) {
        setInvalid(name);
        return;
      }
      updates[name] = number;
    }
    save.mutate(updates);
  }

  return (
    <form
      className="space-y-4"
      noValidate
      onSubmit={(event) => {
        event.preventDefault();
        submit();
      }}
    >
      {fields.map(({ name, min, max, placeholder }) => {
        const field = copy.fields[name];
        const inputId = `${id}-${name}`;
        const isInvalid = invalid === name;
        return (
          <div key={name} className="space-y-1.5">
            <label htmlFor={inputId} className="text-sm font-medium">
              {field.label}
            </label>
            <Input
              id={inputId}
              inputMode="numeric"
              value={
                draft[name] ??
                (settings[name] == null ? "" : String(settings[name]))
              }
              placeholder={placeholder}
              disabled={save.isPending}
              aria-invalid={isInvalid}
              aria-describedby={`${inputId}-hint`}
              className="max-w-56"
              onChange={(event) => {
                setInvalid(null);
                setDraft((current) => ({
                  ...current,
                  [name]: event.target.value,
                }));
              }}
            />
            <p
              id={`${inputId}-hint`}
              className={
                isInvalid
                  ? "text-destructive text-xs"
                  : "text-muted-foreground text-xs"
              }
            >
              {isInvalid
                ? copy.range(min, max)
                : `${field.hint} ${copy.range(min, max)}`}
            </p>
          </div>
        );
      })}
      <p className="text-muted-foreground text-xs">{copy.resetHint}</p>
      <Button
        type="submit"
        disabled={save.isPending || Object.keys(draft).length === 0}
      >
        {save.isPending ? copy.saving : copy.save}
      </Button>
    </form>
  );
}

export function RuntimePreferencesDialog({
  section,
}: {
  section: "skills" | "chat";
}) {
  const { user } = useAuth();
  const { t } = useI18n();
  const copy = t.runtimePreferences[section];
  if (!user) return null;

  return (
    <Dialog>
      <DialogTrigger asChild>
        <Button
          type="button"
          size="sm"
          variant="outline"
          aria-label={copy.title}
        >
          <SlidersHorizontalIcon className="size-4" />
          <span className={section === "chat" ? "hidden sm:inline" : undefined}>
            {copy.title}
          </span>
        </Button>
      </DialogTrigger>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>{copy.title}</DialogTitle>
          <DialogDescription>{copy.description}</DialogDescription>
        </DialogHeader>
        <RuntimePreferencesForm section={section} />
      </DialogContent>
    </Dialog>
  );
}
