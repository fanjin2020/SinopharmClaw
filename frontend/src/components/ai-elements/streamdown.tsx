"use client";

import { Component, type ComponentProps, type ReactNode } from "react";
import { Streamdown } from "streamdown";

import { stripLeakedSystemTags } from "@/core/streamdown/preprocess";
import { installClipboardFallback } from "@/core/clipboard";

export type ClipboardSafeStreamdownProps = ComponentProps<typeof Streamdown>;

// 客户端上下文中仅包含补丁浏览器全域。 跳过 SSR 期间
if (typeof document !== "undefined") {
  installClipboardFallback();
}

// 标记(被流放用于将内容分成块)具有相互
// 递归的标语符——块引出/列表嵌入了几千个
// 深层的调用堆栈，在渲染过程中会溢出调用
// 堆栈，否则会将整个路由都取下。在发送信件
// 时，会回转显示该信件为格式化前的文本。
class StreamdownFallbackBoundary extends Component<
  { raw: ClipboardSafeStreamdownProps["children"]; children: ReactNode },
  { errored: boolean; prevRaw: ClipboardSafeStreamdownProps["children"] }
> {
  state = { errored: false, prevRaw: this.props.raw };

  static getDerivedStateFromError() {
    return { errored: true };
  }

  static getDerivedStateFromProps(
    props: { raw: ClipboardSafeStreamdownProps["children"] },
    state: {
      errored: boolean;
      prevRaw: ClipboardSafeStreamdownProps["children"];
    },
  ) {
    // 当内容变化时重试渲染 e.g. 下一流块。
    if (props.raw !== state.prevRaw) {
      return { errored: false, prevRaw: props.raw };
    }
    return null;
  }

  render() {
    if (this.state.errored) {
      return (
        <div className="break-words whitespace-pre-wrap">
          {typeof this.props.raw === "string" ? this.props.raw : null}
        </div>
      );
    }
    return this.props.children;
  }
}

export function ClipboardSafeStreamdown({
  children,
  ...props
}: ClipboardSafeStreamdownProps) {
  // 脱去被泄露的系统-内部标记( < 记忆 >, <
  // system-reminder >等),在标记下渲染器以生 HTML
  // 方式通过时会使 React 记录"未识别的标记"控制台出错。
  const sanitizedChildren =
    typeof children === "string" ? stripLeakedSystemTags(children) : children;

  return (
    <StreamdownFallbackBoundary raw={sanitizedChildren}>
      <Streamdown {...props}>{sanitizedChildren}</Streamdown>
    </StreamdownFallbackBoundary>
  );
}
