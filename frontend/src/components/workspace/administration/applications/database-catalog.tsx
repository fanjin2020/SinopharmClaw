"use client";

import { CheckCircle2, Database } from "lucide-react";

import { cn } from "@/lib/utils";

// 端口仅用于初始化。已登记连接沿用服务端参数，不展示系统库路径或口令。
export const engines = [
  {
    id: "postgresql",
    name: "PostgreSQL",
    port: 5432,
    schema: "public",
    note: "TLS 只读连接",
  },
  {
    id: "mysql",
    name: "MySQL",
    port: 3306,
    schema: "",
    note: "使用数据库作为模式，需 aiomysql 驱动与 TLS",
  },
  {
    id: "oracle",
    name: "Oracle",
    port: 2484,
    schema: "",
    note: "按服务名连接，需 oracledb 驱动与 TCPS",
  },
  {
    id: "dameng",
    name: "达梦 DM",
    port: 5236,
    schema: "",
    note: "按模式访问，需 dmSQLAlchemy 与 dmAsync 驱动",
  },
  {
    id: "vastbase",
    name: "海量 Vastbase",
    port: 5432,
    schema: "public",
    note: "仅适用于开放 PostgreSQL 兼容协议及 TLS 的实例",
  },
];
const reserved = [
  "SQL Server",
  "IBM Db2",
  "金仓 KingbaseES",
  "openGauss",
  "GaussDB",
  "OceanBase",
  "TiDB",
  "MariaDB",
  "ClickHouse",
  "MongoDB",
];

export function DatabaseCatalog({
  value,
  change,
  registered,
}: {
  value: string;
  change: (key: string) => void;
  registered: { id: string; name: string }[];
}) {
  const choices = [...engines, ...registered];
  return (
    <fieldset className="min-w-0 space-y-2">
      <legend className="mb-2 text-sm font-medium">
        数据库类型或已登记连接
      </legend>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
        {choices.map((item) => (
          <button
            type="button"
            key={item.id}
            aria-pressed={item.id === value}
            onClick={() => change(item.id)}
            className={cn(
              "flex min-h-14 min-w-0 items-center gap-2 rounded-lg border p-3 text-left text-sm transition-colors",
              value === item.id
                ? "border-teal-600 bg-teal-50 text-teal-900 dark:bg-teal-900/40 dark:text-teal-200"
                : "hover:bg-muted",
            )}
          >
            {item.id === value ? (
              <CheckCircle2 size={17} className="shrink-0" />
            ) : (
              <Database size={17} className="text-muted-foreground shrink-0" />
            )}
            <span className="break-all">{item.name}</span>
          </button>
        ))}
      </div>
      <details className="text-muted-foreground text-xs">
        <summary className="cursor-pointer py-1">更多数据库 · 暂未接入</summary>
        <div className="mt-2 flex flex-wrap gap-1.5">
          {reserved.map((label) => (
            <span key={label} className="bg-muted rounded px-2 py-1">
              {label}
            </span>
          ))}
        </div>
      </details>
      <p className="text-muted-foreground text-xs">
        {engines.find((x) => x.id === value)?.note ?? "复用已登记的只读连接"}
      </p>
    </fieldset>
  );
}
