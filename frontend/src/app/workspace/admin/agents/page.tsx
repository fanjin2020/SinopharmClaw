"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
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
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { useAuth } from "@/core/auth/AuthProvider";
import { directoryApi } from "@/core/organization/directory";

interface Entry {
  id: string;
  owner: string;
  display_name: string;
  description: string;
  soul: string;
  updated_at: string;
}
export default function ManagedAgents() {
  const { user } = useAuth();
  const [draft, setDraft] = useState<Entry | null>(null);
  const [busy, setBusy] = useState(false);
  const [q, setQ] = useState("");
  const query = useQuery({
    queryKey: ["managed-agents", user?.id],
    queryFn: ({ signal }) =>
      directoryApi<Entry[]>("agents", "GET", undefined, signal),
    retry: false,
    refetchOnWindowFocus: "always",
  });
  const items = query.data?.filter((item) =>
    (item.owner + " " + item.display_name)
      .toLowerCase()
      .includes(q.trim().toLowerCase()),
  );
  async function save() {
    if (!draft || busy) return;
    const { id, display_name, description, soul, updated_at } = draft;
    setBusy(true);
    try {
      await directoryApi("agents/" + id, "PUT", {
        display_name,
        description,
        soul,
        updated_at,
      });
      toast.success("已更新智能体");
      setDraft(null);
      await query.refetch();
    } catch {
      toast.error("无法保存，请检查权限或重新加载最新版本。");
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="space-y-4">
      <h1 className="text-xl font-semibold">智能体管理</h1>
      <p className="text-muted-foreground text-sm">
        维护管理范围内的名称、简介和工作指令。账号分配与数据权限单独管理。
      </p>
      <Input
        placeholder="搜索智能体或创建者账号"
        value={q}
        onChange={(e) => setQ(e.target.value)}
      />
      {query.isLoading ? (
        <p>正在加载…</p>
      ) : query.error ? (
        <p role="alert">无法读取，请核对管理范围或重新加载。</p>
      ) : items?.length ? (
        items.map((item) => (
          <div
            key={item.id}
            className="flex items-center justify-between gap-5 rounded-xl border p-4"
          >
            <div className="min-w-0">
              <h2 className="truncate font-medium">{item.display_name}</h2>
              <div className="text-muted-foreground mt-1 truncate text-xs">
                {item.owner}
              </div>
              <p className="mt-2 line-clamp-2 text-sm">{item.description}</p>
            </div>
            <Button variant="outline" onClick={() => setDraft(item)}>
              修改
            </Button>
          </div>
        ))
      ) : (
        <p className="text-muted-foreground text-sm">没有符合条件的智能体</p>
      )}
      {draft && !query.error && (
        <Dialog
          open
          onOpenChange={(open) => {
            if (!open && !busy) setDraft(null);
          }}
        >
          <DialogContent className="max-h-[90dvh] overflow-y-auto">
            <DialogHeader>
              <DialogTitle>修改智能体</DialogTitle>
              <DialogDescription>
                创建者账号为 {draft.owner}。保存后对使用此智能体的所有账号生效。
              </DialogDescription>
            </DialogHeader>
            <label className="text-sm">
              名称
              <Input
                value={draft.display_name}
                maxLength={120}
                onChange={(e) =>
                  setDraft({ ...draft, display_name: e.target.value })
                }
              />
            </label>
            <label className="text-sm">
              简介
              <Textarea
                value={draft.description}
                maxLength={4000}
                onChange={(e) =>
                  setDraft({ ...draft, description: e.target.value })
                }
              />
            </label>
            <label className="text-sm">
              工作指令
              <Textarea
                className="max-h-72 min-h-48"
                value={draft.soul}
                maxLength={100000}
                onChange={(e) => setDraft({ ...draft, soul: e.target.value })}
              />
            </label>
            <DialogFooter>
              <Button
                variant="outline"
                disabled={busy}
                onClick={() => setDraft(null)}
              >
                取消
              </Button>
              <Button
                disabled={busy || !draft.display_name.trim()}
                onClick={() => void save()}
              >
                保存
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      )}
    </section>
  );
}
