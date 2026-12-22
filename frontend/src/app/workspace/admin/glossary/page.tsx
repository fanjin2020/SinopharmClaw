"use client";

import { EnterpriseGlossary } from "@/components/workspace/administration/applications/enterprise-glossary";

export default function EnterpriseGlossaryPage() {
  return (
    <section className="max-w-5xl space-y-4">
      <h1 className="text-xl font-semibold">企业术语库</h1>
      <p className="text-muted-foreground text-sm">
        审核并发布共用术语。维护字段字典时，可选择具体字段引用适用的发布版本。
      </p>
      <EnterpriseGlossary defaultOpen />
    </section>
  );
}
