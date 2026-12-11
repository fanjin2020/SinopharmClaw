"use client";

import type { ComponentType, JSX } from "react";
import type { Components, ExtraProps } from "streamdown";

import {
  ReasoningContent,
  type ReasoningContentProps,
} from "@/components/ai-elements/reasoning";
import {
  ClipboardSafeStreamdown,
  type ClipboardSafeStreamdownProps,
} from "@/components/ai-elements/streamdown";
import { cn } from "@/lib/utils";

import { streamdownRenderingPlugins } from "./plugins";
import {
  useSafeStreamdownChildren,
  useSafeStreamdownMarkdown,
} from "./safe-children";

export type StreamdownComponentOverrides = {
  [Key in keyof JSX.IntrinsicElements]?:
    | ComponentType<JSX.IntrinsicElements[Key] & ExtraProps>
    | keyof JSX.IntrinsicElements;
} & {
  inlineCode?: ComponentType<JSX.IntrinsicElements["code"] & ExtraProps>;
};

/**
 * 适应正常的内在元素覆盖到 Strawown 组件映射。
 *
 * 流出 2.5 的公用 `Components` 类型将这
 * 些覆盖与一个全覆盖的索引签名结合起来，其通用道具拒绝正确
 * 打出 React 组件。 运行时合同仍然接受这个标准组件
 * 图，因此保留在这个边界上而不是每个调用者所投放的相容性。
 */
export function toStreamdownComponents(
  components: StreamdownComponentOverrides,
): Components {
  return components as unknown as Components;
}

export function SafeStreamdown({
  children,
  plugins = streamdownRenderingPlugins,
  ...props
}: ClipboardSafeStreamdownProps) {
  const safeChildren = useSafeStreamdownChildren(children);

  return (
    <ClipboardSafeStreamdown plugins={plugins} {...props}>
      {safeChildren}
    </ClipboardSafeStreamdown>
  );
}

export function SafeMessageResponse({
  children,
  className,
  plugins = streamdownRenderingPlugins,
  ...props
}: ClipboardSafeStreamdownProps) {
  const safeChildren = useSafeStreamdownChildren(children);

  // 将此包件保存在注册生成的 MessageResponse 组件外。
  // 这部作品只记着儿童，而Stranstoin的动画生命周期
  // 也需要 isAnimating /动画道具的改变才能产生。
  return (
    <ClipboardSafeStreamdown
      className={cn(
        "size-full [&>*:first-child]:mt-0 [&>*:last-child]:mb-0",
        className,
      )}
      plugins={plugins}
      {...props}
    >
      {safeChildren}
    </ClipboardSafeStreamdown>
  );
}

export function SafeReasoningContent({
  children,
  ...props
}: ReasoningContentProps) {
  const safeChildren = useSafeStreamdownMarkdown(children);

  return <ReasoningContent {...props}>{safeChildren}</ReasoningContent>;
}
