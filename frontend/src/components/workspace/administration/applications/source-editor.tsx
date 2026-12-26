"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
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

import { ApiMapping, CodeMapping, readMapping } from "./api-mapping";
import { DatabaseCatalog, engines } from "./database-catalog";
import { describeImpact, type Impact } from "./impact";

export function SourceEditor({
  app,
  source,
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

  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const engine = engines.find((x) => x.id === connection);
  const own = kind === "database" && !!engine;
  const profile = source?.connection === connection ? source : undefined;
  async function save(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (pending) return;
    const data = new FormData(e.currentTarget);
    const read = (key: string) => {
      const value = data.get(key);
      return typeof value === "string" ? value.trim() : "";
    };
    let company_map: Record<string, string>;
    try {
      company_map = readMapping(read("company_map"));
    } catch (e) {
      setError(e instanceof Error ? e.message : "请核对公司编码映射");
      return;
    }
    // 切换实例、库或模式时需要重新选表，避免自动沿用原库的同名对象。
    const moved =
      kind === "database" &&
      !!source &&
      (!profile ||
        (own &&
          (source.host !== read("host") ||
            source.port !== Number(read("port")) ||
            (connection !== "dameng" && source.database !== read("database")) ||
            (connection !== "mysql" &&
              source.db_schema !== read("db_schema")))));
    const record = {
      company_map,
      name: read("name"),
      keywords: splitWords(read("keywords")),
      enabled: data.has("enabled"),
      kind,
      revision: source?.revision ?? 0,
      connection: kind === "database" ? connection : "",
      ...(kind === "database"
        ? { tables: moved ? [] : (profile?.tables ?? []) }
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
            api_labels: JSON.parse(read("api_labels")) as Record<
              string,
              string
            >,
            method: read("method"),
            readonly_post: data.has("readonly_post"),
            page_param: read("page_param"),
            size_param: read("size_param"),
            page_size: Number(read("page_size")),
            client_id: read("client_id"),
            token_path: read("token_path"),
            company_field: read("company_field"),
            value_field: read("value_field"),
            group_field: read("group_field"),
            record_keys: read("record_keys")
              .split(/[,，]/)
              .map((key) => key.trim())
              .filter(Boolean),
            snapshot_field: read("snapshot_field"),
            page_field: read("page_field"),
            total_field: read("total_field"),
          }
        : {}),
      ...(data.get("secret") ? { secret: data.get("secret") } : {}),
      clear_secret: data.has("clear_secret"),
    };
    setPending(true);
    setError("");
    try {
      let stamp: string | undefined;
      if (
        source &&
        (moved ||
          source.enabled !== record.enabled ||
          record.clear_secret ||
          record.secret ||
          JSON.stringify(source.company_map ?? {}) !==
            JSON.stringify(company_map) ||
          source.username !== record.username ||
          (kind === "api" &&
            ((source.method ?? "GET") !== record.method ||
              (source.path ?? "") !== record.path ||
              (source.company_field ?? "") !== record.company_field ||
              (source.token_path ?? "") !== record.token_path ||
              (source.client_id ?? "") !== record.client_id)) ||
          (source.host ?? "") !== (record.host ?? "") ||
          (source.url ?? "") !== ("url" in record ? record.url : ""))
      ) {
        const overview = source.published
          ? await directoryApi<Impact>(
              `applications/${app.id}/sources/${source.id}/impact?revision=${source.revision}`,
            )
          : undefined;
        if (
          !window.confirm(
            (overview ? describeImpact(overview) + "\n" : "") +
              "同库同账号改密将先验证后切换。调整来源映射、连接目标或 API 凭据需重新审核受影响的资源与角色，确认继续？",
          )
        )
          return;
        stamp = overview?.stamp;
      }
      const saved = await directoryApi<{ id: string }>(
        ...(source
          ? ([
              `applications/${encodeURIComponent(app.id)}/sources/${encodeURIComponent(source.id)}`,
              "PUT",
            ] as const)
          : ([
              `applications/${encodeURIComponent(app.id)}/sources`,
              "POST",
            ] as const)),
        stamp ? { ...record, impact_stamp: stamp } : record,
      );
      let note = "已保存数据源";
      const mayVerify =
        !own ||
        app.database_targets?.some(
          (target) =>
            target.active &&
            target.host === record.host &&
            target.port === record.port,
        );
      if (kind === "database" && own && !mayVerify) {
        note = "连接已保存，请在该连接下批准访问地址。";
      }
      if (kind === "database" && record.enabled && saved?.id && mayVerify) {
        try {
          const checked = await directoryApi<{ message: string }>(
            `applications/${encodeURIComponent(app.id)}/sources/${encodeURIComponent(saved.id)}/verify`,
            "POST",
          );
          note = "连接已保存。" + checked.message;
        } catch (error) {
          note = "";
          toast.warning(
            "连接已保存，验证未通过。" +
              (error instanceof Error
                ? error.message
                : "请检查授权与连接设置。"),
          );
        }
      }
      await refresh().catch(() =>
        toast.error("已保存，列表刷新失败，请刷新页面。"),
      );
      if (note) toast.success(note);
      close();
    } catch (e) {
      setError(e instanceof Error ? e.message : "保存失败");
    } finally {
      setPending(false);
    }
  }
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !pending) close();
      }}
    >
      <DialogContent
        showCloseButton={!pending}
        className="max-h-[92dvh] overflow-y-auto sm:max-w-3xl"
      >
        <DialogHeader>
          <DialogTitle>
            {source ? "编辑" : "新增"}
            {kinds[kind]}
          </DialogTitle>
          <DialogDescription>
            {app.name} · 应用成员和字段权限在「组织与账号」维护。
          </DialogDescription>
        </DialogHeader>
        <form className="space-y-4 text-sm" onSubmit={save}>
          {kind === "database" && (
            <>
              <DatabaseCatalog
                value={connection}
                change={setConnection}
                registered={(db.data ?? [])
                  .filter((x) => x.registered)
                  .map((x) => ({
                    id: x.id,
                    name:
                      x.kind === "system"
                        ? "系统人力库 · " + (x.engine ?? "SQLite")
                        : x.name,
                  }))}
              />
              {db.isError && (
                <p role="alert" className="text-destructive">
                  无法读取已登记连接
                </p>
              )}
            </>
          )}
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
                <p className="bg-muted/50 text-muted-foreground col-span-full rounded-lg p-3 text-xs leading-5">
                  {own
                    ? "保存后回到连接卡片，按提示批准地址、验证和选表。更换实例、库或模式需要重新选表。"
                    : "已登记的连接只显示获准的业务对象。保存后可在「浏览并选表」中调整。"}
                </p>
                {own && (
                  <div className="contents" key={connection}>
                    <label>
                      主机
                      <Input
                        required
                        name="host"
                        defaultValue={profile?.host}
                      />
                    </label>
                    <label>
                      端口
                      <Input
                        name="port"
                        type="number"
                        required
                        min={1}
                        max={65535}
                        defaultValue={profile?.port ?? engine.port}
                      />
                    </label>
                    {connection !== "dameng" && (
                      <label>
                        {connection === "oracle" ? "服务名" : "数据库"}
                        <Input
                          name="database"
                          required
                          defaultValue={profile?.database}
                        />
                      </label>
                    )}
                    {connection !== "mysql" && (
                      <label>
                        模式
                        <Input
                          name="db_schema"
                          required
                          defaultValue={profile?.db_schema ?? engine.schema}
                        />
                      </label>
                    )}
                    <label>
                      只读账号
                      <Input
                        name="username"
                        required
                        autoComplete="off"
                        defaultValue={profile?.username}
                      />
                    </label>
                  </div>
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
                {kind === "api" && <ApiMapping source={source} />}
              </>
            )}
            {(own || kind === "api") && (
              <label key={connection}>
                {own ? "数据库密码" : "Bearer 令牌或 OAuth 客户端密钥"}
                <Input
                  name="secret"
                  type="password"
                  autoComplete="new-password"
                  required={own && !profile?.has_secret}
                  placeholder={profile?.has_secret ? "留空保留已加密凭据" : ""}
                />
              </label>
            )}
            {kind === "api" && source?.has_secret && (
              <label>
                <input type="checkbox" name="clear_secret" /> 清除原令牌
              </label>
            )}
          </div>
          {(kind === "api" ||
            (kind === "database" && connection !== "system-hr")) && (
            <CodeMapping source={kind === "api" ? source : profile} />
          )}
          <p className="text-muted-foreground text-xs">
            {kind === "web"
              ? "网页仅用于资料配置，专业数据问答不会读取网页。"
              : kind === "api"
                ? "只允许固定 HTTPS 查询。分页从第 1 页开始，页码及页大小参数须配对配置。OAuth 仅支持同主机的客户端凭据模式。调整连接参数后请复核字段及授权。"
                : "数据库连接通过只读事务访问。更换目标后请重新学习并审核字段。"}
          </p>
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
      </DialogContent>
    </Dialog>
  );
}
