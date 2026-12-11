import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { describe, expect, it } from "@rstest/core";

import {
  RESERVED_SLASH_SKILL_NAMES,
  SLASH_SKILL_RE,
} from "@/core/skills/slash";

interface ContractFile {
  reserved_slash_skill_names: string[];
  skill_name_pattern: string;
}

const CONTRACT_PATH = resolve(
  __dirname,
  "../../../../../contracts/slash_skill_contract.json",
);
const CONTRACT: ContractFile = JSON.parse(
  readFileSync(CONTRACT_PATH, "utf-8"),
) as ContractFile;

describe("slash-skill contract", () => {
  it("reserved names match the shared contract fixture", () => {
    expect([...RESERVED_SLASH_SKILL_NAMES].sort()).toEqual(
      [...CONTRACT.reserved_slash_skill_names].sort(),
    );
  });

  it("skill-name grammar matches the shared contract fixture", () => {
    // 合同存储了Python-canonical图案(未逃脱 `/` ).
    // 使两者通过 RegExp 构造器实现正常化，从而不会因为 JS
    // 从划界器中脱出 `\/` 而使比较被 `.source` 所绊倒。
    expect(SLASH_SKILL_RE.source).toBe(
      new RegExp(CONTRACT.skill_name_pattern).source,
    );
  });
});
