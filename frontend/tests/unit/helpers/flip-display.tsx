import type { ComponentProps } from "react";

import type { FlipDisplay as AnimatedFlipDisplay } from "@/components/workspace/flip-display";

// 内容/状态测试保持真实 React 的行为，而不在"快乐" DOM 中行使Motion
// 的浏览器动画生命周期。 Preserve keyed child remounts.
export function FlipDisplay({
  uniqueKey,
  children,
  className,
}: ComponentProps<typeof AnimatedFlipDisplay>) {
  return (
    <div className={className}>
      <div key={uniqueKey}>{children}</div>
    </div>
  );
}
