"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { loadOrganizationDirectory } from "@/core/organization/api";

import { selectStyle, type DepartmentAlignment } from "./intelligence-types";

export function JointDepartmentApproval({
  value,
  update,
}: {
  value?: DepartmentAlignment;
  update: (value?: DepartmentAlignment) => void;
}) {
  const [query, setQuery] = useState("");
  const [choices, setChoices] = useState<
    { id: string; code: string; name: string }[]
  >([]);
  const [loading, setLoading] = useState(false);
  const [message, setMessage] = useState("");

  async function find() {
    setLoading(true);
    setMessage("");
    setChoices([]);
    try {
      const matches = await loadOrganizationDirectory(
        "company",
        query.trim(),
        0,
      );
      const available = matches.items.filter((item) => item.active);
      setChoices(available);
      if (matches.next_offset !== null)
        setMessage("请缩小搜索范围以找到所需法人。");
      else if (available.length === 0) setMessage("未找到启用的法人。");
    } catch (cause) {
      setMessage(cause instanceof Error ? cause.message : "无法查询组织目录");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="space-y-2 rounded-lg border p-3">
      <label className="flex items-center gap-2">
        <input
          type="checkbox"
          checked={!!value}
          onChange={(event) =>
            update(
              event.target.checked
                ? { company_id: "", start: 0, end: 0 }
                : undefined,
            )
          }
        />
        启用指定法人的部门对齐试算
      </label>
      {value && (
        <>
          <p className="text-muted-foreground text-xs">
            审核前请确认各来源期间一致、业务覆盖相同，并按平台部门主键完整配置一对一映射。
          </p>
          <div className="flex flex-wrap items-end gap-2">
            <label>
              搜索法人
              <Input
                value={query}
                maxLength={255}
                onChange={(event) => setQuery(event.target.value)}
                placeholder="法人名称或编码"
              />
            </label>
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={loading || !query.trim()}
              onClick={() => void find()}
            >
              搜索
            </Button>
          </div>
          {message && (
            <p role="status" className="text-sm">
              {message}
            </p>
          )}
          <div className="grid gap-2 sm:grid-cols-3">
            <label>
              对齐法人
              <select
                required
                className={selectStyle}
                value={value.company_id}
                onChange={(event) =>
                  update({ ...value, company_id: event.target.value })
                }
              >
                <option value="">选择法人</option>
                {value.company_id &&
                  !choices.some((item) => item.id === value.company_id) && (
                    <option value={value.company_id}>{value.company_id}</option>
                  )}
                {choices.map(({ id, code, name }) => (
                  <option key={id} value={id}>
                    {name} · {code} · {id.slice(0, 8)}
                  </option>
                ))}
              </select>
            </label>
            <label>
              映射生效年月
              <Input
                required
                pattern="[0-9]{6}"
                maxLength={6}
                inputMode="numeric"
                value={value.start || ""}
                onChange={(event) =>
                  update({ ...value, start: Number(event.target.value) || 0 })
                }
              />
            </label>
            <label>
              映射截止年月
              <Input
                required
                pattern="[0-9]{6}"
                maxLength={6}
                inputMode="numeric"
                value={value.end || ""}
                onChange={(event) =>
                  update({ ...value, end: Number(event.target.value) || 0 })
                }
              />
            </label>
          </div>
        </>
      )}
    </div>
  );
}
