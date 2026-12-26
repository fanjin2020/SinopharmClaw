import { useState } from "react";

import { Button } from "@/components/ui/button";

import { api, type RegistryData } from "./api";

const labels = [
  ["author", "创作与试跑"],
  ["review", "审核共享"],
  ["publish", "发布与回滚"],
] as const;

export function RoleActions({ app, role }: { app: string; role: string }) {
  const [current, set] = useState<string[]>();
  const [busy, lock] = useState(false);
  const [notice, show] = useState("");
  const path = `/${encodeURIComponent(app)}/roles` as const;
  async function refresh(next?: string[]) {
    lock(true);
    show("");
    try {
      if (next)
        await api(`${path}/${encodeURIComponent(role)}`, {
          actions: next,
          expected: current,
        });
      const roles = await api<RegistryData["roles"]>(path);
      const item = roles.find((v) => v.id === role);
      set(item?.actions);
      show(
        item ? (next ? "工坊权限已保存" : "") : "角色归属已变化，请重新打开",
      );
    } catch (e) {
      set(undefined);
      show(e instanceof Error ? e.message : "操作失败，请重新加载");
    } finally {
      lock(false);
    }
  }
  return (
    <div className="space-y-2 rounded-md border p-3 text-sm">
      {current ? (
        <>
          <b>业务技能工坊</b>
          <p>单独确认后立即生效。不会增加公司、数据或导出权限。</p>
          <div className="flex flex-wrap gap-3">
            {labels.map(([key, name]) => (
              <label key={key}>
                <input
                  type="checkbox"
                  checked={current.includes(key)}
                  disabled={busy}
                  onChange={(e) => {
                    const add = e.target.checked;
                    if (
                      window.confirm(
                        "立即" +
                          (add ? "授予" : "撤回") +
                          "该角色的“" +
                          name +
                          "”权限？",
                      )
                    )
                      void refresh(
                        add
                          ? [...current, key]
                          : current.filter((k) => k !== key),
                      );
                  }}
                />{" "}
                {name}
              </label>
            ))}
          </div>
        </>
      ) : (
        <Button
          type="button"
          size="sm"
          variant="outline"
          disabled={busy}
          onClick={() => void refresh()}
        >
          配置工坊操作权限
        </Button>
      )}
      {notice && <p role="status">{notice}</p>}
    </div>
  );
}
