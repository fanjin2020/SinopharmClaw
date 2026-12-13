"use client";

import { BookOpenIcon } from "lucide-react";
import Link from "next/link";

import { AuroraText } from "@/components/ui/aurora-text";
import { Button } from "@/components/ui/button";

import { Section } from "../section";

export function CommunitySection() {
  return (
    <Section
      title={
        <AuroraText colors={["#60A5FA", "#A5FA60", "#A560FA"]}>
          使用文档
        </AuroraText>
      }
      subtitle="了解国药云智的工作台、权限与智能报告。"
    >
      <div className="flex justify-center">
        <Button className="text-xl" size="lg" asChild>
          <Link href="/zh/docs" target="_blank" rel="noopener noreferrer">
            <BookOpenIcon />
            查看文档
          </Link>
        </Button>
      </div>
    </Section>
  );
}
