"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useAuth } from "@/core/auth/AuthProvider";
import {
  DATABASE_SOURCE_QUERY_KEY,
  loadDatabaseSources,
} from "@/core/data-sources/api";
import {
  kinds,
  splitWords,
  type EditorProps,
  type Source,
  type SourceKind,
} from "@/core/organization/applications";
import { directoryApi } from "@/core/organization/directory";

import { RoleOptions } from "./role-options";

export function SourceEditor({
  app,
  source,
  roles,
  kind,
  refresh,
  close,
}: EditorProps & { source?: Source; kind: SourceKind; close: () => void }) {
  const { user } = useAuth();
  const db = useQuery({
    queryKey: [...DATABASE_SOURCE_QUERY_KEY, user?.id],
    queryFn: ({ signal }) => loadDatabaseSources(signal),
    enabled: kind === "database",
  });
  const [connection, setConnection] = useState(
    source?.connection ?? "postgresql",
  );
  const [grants, setGrants] = useState(source?.role_ids ?? []);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const own = kind === "database" && connection === "postgresql";
  async function save(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (pending) return;
    const data = new FormData(e.currentTarget);
    const read = (key: string) => {
      const value = data.get(key);
      return typeof value === "string" ? value.trim() : "";
    };
    const record = {
      name: read("name"),
      keywords: splitWords(read("keywords")),
      role_ids: grants,
      enabled: data.has("enabled"),
      kind,
      revision: source?.revision ?? 0,
      connection: kind === "database" ? connection : "",
      ...(kind === "database"
        ? { tables: splitWords(read("tables")) }
        : { url: read("url") }),
      ...(own
        ? {
            host: read("host"),
            database: read("database"),
            username: read("username"),
            port: Number(read("port")),
            db_schema: read("db_schema"),
          }
        : {}),
      ...(kind === "api"
        ? {
            path: read("path"),
            company_field: read("company_field"),
            value_field: read("value_field"),
          }
        : {}),
      ...(data.get("secret") ? { secret: data.get("secret") } : {}),
      clear_secret: data.has("clear_secret"),
    };
    setPending(true);
    setError("");
    try {
      await directoryApi(
        "applications/" + app.id + "/sources" + (source ? "/" + source.id : ""),
        source ? "PUT" : "POST",
        record,
      );
      await refresh();
      toast.success("已保存数据源");
      close();
    } catch (e) {
      setError(e instanceof Error ? e.message : "保存失败");
    } finally {
      setPending(false);
    }
  }
  return (
    <form className="space-y-4 rounded-xl border p-4 text-sm" onSubmit={save}>
      <h3 className="font-semibold">
        {source ? "编辑" : "新增"}
        {kinds[kind]} · {app.name}
      </h3>
      <div className="grid gap-3 md:grid-cols-2">
        <label>
          来源名称
          <Input
            required
            maxLength={100}
            name="name"
            defaultValue={source?.name}
          />
        </label>
        <label>
          问答关键词
          <Input
            name="keywords"
            placeholder="用逗号分隔"
            required={kind !== "database"}
            defaultValue={source?.keywords.join("，")}
          />
        </label>
        {kind === "database" ? (
          <>
            <label className="flex flex-col gap-1">
              连接
              <select
                className="bg-background rounded-md border p-2"
                value={connection}
                onChange={(e) => setConnection(e.target.value)}
              >
                <option value="postgresql">新增 PostgreSQL 只读连接</option>
                {db.data
                  ?.filter((x) => x.registered)
                  .map((x) => (
                    <option key={x.id} value={x.id}>
                      {x.kind === "system"
                        ? "系统人力库 · " + x.engine
                        : x.name}
                    </option>
                  ))}
              </select>
            </label>
            <label>
              可学习的表或视图
              <Input
                name="tables"
                required={own}
                placeholder={
                  own ? "例如 balance, account" : "留空使用已登记的业务表"
                }
                defaultValue={source?.tables?.join("，")}
              />
            </label>
            {own && (
              <>
                <label>
                  主机
                  <Input required name="host" defaultValue={source?.host} />
                </label>
                <label>
                  端口
                  <Input
                    name="port"
                    type="number"
                    required
                    min={1}
                    max={65535}
                    defaultValue={source?.port ?? 5432}
                  />
                </label>
                <label>
                  数据库
                  <Input
                    name="database"
                    required
                    defaultValue={source?.database}
                  />
                </label>
                <label>
                  模式
                  <Input
                    name="db_schema"
                    required
                    defaultValue={source?.db_schema ?? "public"}
                  />
                </label>
                <label>
                  只读账号
                  <Input
                    name="username"
                    required
                    autoComplete="off"
                    defaultValue={source?.username}
                  />
                </label>
              </>
            )}
          </>
        ) : (
          <>
            <label className="md:col-span-2">
              固定 HTTPS 地址
              <Input
                name="url"
                required
                type="url"
                placeholder="不含密钥、查询参数或锚点"
                defaultValue={source?.url}
              />
            </label>
            {kind === "api" && (
              <>
                <label>
                  结果数组路径
                  <Input
                    name="path"
                    placeholder="如 data.rows，根数组留空"
                    defaultValue={source?.path}
                  />
                </label>
                <label>
                  公司编码字段
                  <Input
                    name="company_field"
                    required
                    placeholder="company_code"
                    defaultValue={source?.company_field}
                  />
                </label>
                <label>
                  数值字段
                  <Input
                    name="value_field"
                    placeholder="如 amount，留空只计数"
                    defaultValue={source?.value_field}
                  />
                </label>
              </>
            )}
          </>
        )}
        {(own || kind === "api") && (
          <label>
            {own ? "数据库密码" : "Bearer 令牌（可选）"}
            <Input
              name="secret"
              type="password"
              autoComplete="new-password"
              required={own && !source?.has_secret}
              placeholder={source?.has_secret ? "留空保留已加密凭据" : ""}
            />
          </label>
        )}
        {kind === "api" && source?.has_secret && (
          <label>
            <input type="checkbox" name="clear_secret" /> 清除原令牌
          </label>
        )}
      </div>
      <p className="text-muted-foreground text-xs">
        {kind === "web"
          ? "仅连接公开静态网页。匹配关键词后读取网页摘录，不用于受公司范围限制的资料。"
          : kind === "api"
            ? "按需请求公开网络上的 HTTPS GET 接口，按公司编码过滤本次返回的 JSON 数组后统计，不回显明细。"
            : "数据库连接通过只读事务访问。更换目标后请重新学习并审核字段。"}
      </p>
      <p>来源角色（不选时应用成员可使用，业务表权限仍单独校验）</p>
      <RoleOptions roles={roles} value={grants} onChange={setGrants} />
      <label className="block">
        <input
          type="checkbox"
          name="enabled"
          defaultChecked={source?.enabled ?? true}
        />{" "}
        启用此来源
      </label>
      {error && (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      )}
      <div className="flex justify-end gap-2">
        <Button
          type="button"
          disabled={pending}
          variant="outline"
          onClick={close}
        >
          取消
        </Button>
        <Button type="submit" disabled={pending}>
          保存连接
        </Button>
      </div>
    </form>
  );
}
