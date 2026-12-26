import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { useScopedState } from "@/core/use-scoped-state";

import {
  connectChannelProvider,
  listChannelConnections,
  listChannelProviders,
} from "./api";
import { startConnectionPoll, type ConnectPollHandle } from "./connect-poll";
import { channelConnectionsQueryKey, channelProviderQueryKey } from "./hooks";
import type { ChannelProviderId } from "./types";

/** 向用户显示一个约束性代码， 并且它停止工作的时刻。 */
export type PendingBindingCode = {
  code: string;
  expiresAt: number;
};

export type BindingCodeStage =
  | "loading"
  | "binding"
  | "connected"
  | "error"
  | "expired";

// 后端的代码寿命，用于一个省略或被套接字 `expires_in` 的反应。
const DEFAULT_CODE_LIFETIME_S = 600;

/**
 * 将登录用户链接到一个提供方其机器人接受 `/connect <code>`:
 * 重新使用用户可能已经复制或刻录过代码， 保留在屏
 * 幕上直到其过期， 并进行民意调查直到机器人报告约束。
 * 卸载会停止民意调查。 `retry` 开始。
 */
export function useBindingCode({
  provider,
  alreadyConnected = false,
  bindingToResume,
}: {
  provider: ChannelProviderId;
  /** 提供方已经报告连接，所以不需要代码。 */
  alreadyConnected?: boolean;
  /** 重用到原定的最后期限，而不是刻出另一个代码。 */
  bindingToResume?: PendingBindingCode | null;
}) {
  const queryClient = useQueryClient();
  const [attempt, setAttempt] = useState(0);
  const scope = JSON.stringify([
    provider,
    alreadyConnected,
    bindingToResume,
    attempt,
  ]);
  const [stage, setStage] = useScopedState<BindingCodeStage>(
    scope,
    alreadyConnected ? "connected" : "loading",
  );
  const [binding, setBinding] = useScopedState<PendingBindingCode | null>(
    scope,
    null,
  );
  const [error, setError] = useScopedState<unknown>(scope, null);
  const [copied, setCopied] = useScopedState(scope, false);
  const [copyFailed, setCopyFailed] = useScopedState(scope, false);

  useEffect(() => {
    if (alreadyConnected) {
      return;
    }
    let stopped = false;
    let poller: ConnectPollHandle | undefined;
    let expiry: ReturnType<typeof setTimeout> | undefined;
    const connected = () => {
      if (stopped) return;
      clearTimeout(expiry);
      setStage("connected");
      void queryClient.invalidateQueries({ queryKey: channelProviderQueryKey });
      void queryClient.invalidateQueries({
        queryKey: channelConnectionsQueryKey,
      });
    };
    // 暂停一分机，所以严格模式的设
    // 置/清理探测器不能薄荷第二码。
    const start = setTimeout(() => {
      void (async () => {
        // 呼叫器提供方可以被 stale (运行时设置的
        // 响应不包括已有的用户绑定),所以在计时前检查。
        const current = await queryClient.fetchQuery({
          queryKey: channelProviderQueryKey,
          queryFn: listChannelProviders,
          staleTime: 0,
        });
        if (stopped) return;
        if (
          current.providers.some(
            (item) =>
              item.provider === provider &&
              item.connection_status === "connected",
          )
        ) {
          connected();
          return;
        }
        // 保存一个用户可能已经复制的命令， 并附有其最
        // 初的最后期限， 而不是把它们送回另一个命令。
        let nextBinding = bindingToResume;
        if (!nextBinding || nextBinding.expiresAt <= Date.now()) {
          const result = await connectChannelProvider(provider);
          const lifetime =
            Number.isFinite(result.expires_in) && result.expires_in > 0
              ? result.expires_in
              : DEFAULT_CODE_LIFETIME_S;
          nextBinding = {
            code: result.code,
            expiresAt: Date.now() + lifetime * 1000,
          };
        }
        if (stopped) return;
        setBinding(nextBinding);
        const expiresIn = (nextBinding.expiresAt - Date.now()) / 1000;
        if (expiresIn <= 0) {
          setStage("expired");
          return;
        }
        setStage("binding");
        expiry = setTimeout(() => {
          poller?.cancel();
          if (!stopped) setStage("expired");
        }, expiresIn * 1000);
        poller = startConnectionPoll({
          provider,
          expiresInSeconds: expiresIn,
          fetchConnections: () =>
            queryClient.fetchQuery({
              queryKey: channelConnectionsQueryKey,
              queryFn: listChannelConnections,
              staleTime: 0,
            }),
          onConnected: connected,
        });
      })().catch((reason: unknown) => {
        if (stopped) return;
        setError(reason);
        setStage("error");
      });
    }, 0);
    return () => {
      stopped = true;
      clearTimeout(start);
      clearTimeout(expiry);
      poller?.cancel();
    };
  }, [
    alreadyConnected,
    attempt,
    bindingToResume,
    provider,
    queryClient,
    setBinding,
    setError,
    setStage,
  ]);

  return {
    stage,
    /** 显示的最新代码。 过期后保留， 以便重启可以将其还原。 */
    binding,
    command: binding ? `/connect ${binding.code}` : "",
    /** 最后一次尝试为何失败，而 `stage` 则是"过错". */
    error,
    copied,
    copyFailed,
    /** 记录剪贴板写作 `command`;每次尝试都开始不复制。 */
    reportCopy: (ok: boolean) => {
      if (ok) {
        setCopied(true);
        setCopyFailed(false);
      } else {
        setCopyFailed(true);
      }
    },
    /** 开始新的尝试:再利用 `bindingToResume` 如果仍然有效，否则会被薄荷。 */
    retry: () => setAttempt((value) => value + 1),
  };
}
