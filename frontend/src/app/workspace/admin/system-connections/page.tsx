"use client";

import { useState } from "react";

import { Input } from "@/components/ui/input";
import { DatabaseSourceGallery } from "@/components/workspace/capabilities/database-source-gallery";

export default function SystemConnectionsPage() {
  const [query, setQuery] = useState("");
  return (
    <section className="space-y-4">
      <h1 className="text-xl font-semibold">系统连接</h1>
      <p className="text-muted-foreground text-sm">
        在此验证和维护平台登记的数据库连接。应用选表、字典和指标在「数据源与字典」维护。
      </p>
      <Input
        className="max-w-sm"
        aria-label="搜索系统连接"
        placeholder="搜索系统连接"
        value={query}
        onChange={(event) => setQuery(event.target.value)}
      />
      <DatabaseSourceGallery query={query} />
    </section>
  );
}
