"use client";

import { StarFilledIcon } from "@radix-ui/react-icons";
import { useEffect, useState } from "react";

import { NumberTicker } from "@/components/ui/number-ticker";

/**
 * 将运行时恒星计数添加到一个没有客户端代号的已提前发信头上。
 * 没有道具。 在无法使用时隐藏可选的计数并取消在未挂载上。
 */
export function StarCounter() {
  const [stars, setStars] = useState<number | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    // 根版式没有查询提供方。这个一发的装饰请求留下了
    // 主页渲染静态并 GitHub 在服务器上被隐形。
    void fetch("/github-stars", { signal: controller.signal })
      .then(async (response) => {
        if (!response.ok || response.status === 204) return;
        const data = (await response.json()) as { stars?: unknown };
        if (
          !controller.signal.aborted &&
          typeof data.stars === "number" &&
          Number.isSafeInteger(data.stars) &&
          data.stars >= 0
        ) {
          setStars(data.stars);
        }
      })
      .catch(() => {
        // 无法使用的可选计数器不得断开 GitHub 链接。
      });
    return () => controller.abort();
  }, []);

  if (stars === null) return null;
  return (
    <>
      <StarFilledIcon className="size-4 transition-colors duration-300 group-hover:text-yellow-500" />
      <NumberTicker className="font-mono tabular-nums" value={stars} />
    </>
  );
}
