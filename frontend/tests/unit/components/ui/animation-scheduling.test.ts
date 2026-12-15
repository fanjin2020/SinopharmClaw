import { readFileSync } from "node:fs";
import { join } from "node:path";

import { describe, expect, it } from "@rstest/core";

const frontendRoot = join(import.meta.dirname, "../../../..");

describe("decorative animation scheduling", () => {
  it("首页使用静态品牌图，不启动后台动画循环", () => {
    const source = readFileSync(
      join(frontendRoot, "src/components/landing/hero.tsx"),
      "utf8",
    );

    expect(source).toContain('src="/images/gorilla.svg"');
    expect(source).not.toContain("@/components/ui/galaxy");
    expect(source).not.toContain("requestAnimationFrame");
    expect(source).not.toContain('"use client"');
  });

  it("scopes and coalesces Magic Bento spotlight pointer work", () => {
    const source = readFileSync(
      join(
        frontendRoot,
        "src/components/landing/sections/whats-new-section.tsx",
      ),
      "utf8",
    );

    expect(source).toContain("useRenderActivity");
    expect(source).toContain("enableSpotlight={false}");
    expect(source).toContain('import("@/components/ui/magic-bento")');
    expect(source).toContain("ssr: false");
    expect(source).toContain(
      "useRenderActivity(bentoContainerRef, false, false)",
    );
    expect(source).toContain("disableAnimations={reducedMotion}");
    expect(source).toContain('container.addEventListener("pointermove"');
    expect(source).toContain("pendingPointerFrame");
  });

  it("does not load the skills animation before its section is visible", () => {
    const source = readFileSync(
      join(frontendRoot, "src/components/landing/sections/skills-section.tsx"),
      "utf8",
    );

    expect(source).toContain('import("../progressive-skills-animation")');
    expect(source).toContain("ssr: false");
    expect(source).toContain("useRenderActivity(animationRef, false)");
    expect(source).toContain(
      "renderAnimation && <ProgressiveSkillsAnimation />",
    );
  });
});
