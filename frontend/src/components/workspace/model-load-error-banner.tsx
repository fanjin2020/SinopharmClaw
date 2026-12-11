"use client";

import { useRef, useState } from "react";

import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { UnauthorizedError } from "@/core/api/errors";
import { useAuth } from "@/core/auth/AuthProvider";
import { useI18n } from "@/core/i18n/hooks";
import { useModels } from "@/core/models/hooks";

import { shouldShowOfflineBanner } from "./gateway-offline-banner-helpers";

interface ModelLoadErrorBannerProps {
  gatewayUnavailable?: boolean;
}

export function ModelLoadErrorBanner({
  gatewayUnavailable = false,
}: ModelLoadErrorBannerProps) {
  const { t } = useI18n();
  const { user } = useAuth();
  const [isRetrying, setIsRetrying] = useState(false);
  // 观察共享查询而不启动它。模型消费者仍然负
  // 责加载。这个单一观察者只集中他们的反馈。
  const { error, isFetching, refetch } = useModels({ enabled: false });
  const visibleErrorRef = useRef<Error | null>(null);

  // TanStack 在另一个观察者反射时清除了空查询错误。
  // 保持旗子的稳定，直到共享请求成功或失败。
  if (error) {
    visibleErrorRef.current = error;
  } else if (!isFetching) {
    visibleErrorRef.current = null;
  }
  const visibleError = error ?? visibleErrorRef.current;

  const retry = async () => {
    setIsRetrying(true);
    try {
      await refetch();
    } finally {
      setIsRetrying(false);
    }
  };

  // 共享获取器已经针对此错误开始登录方向调整。
  // 在导航过程中发出针对具体模型的
  // 警告将是重复的和误导性的反馈。
  if (
    (!visibleError && !isRetrying) ||
    visibleError instanceof UnauthorizedError ||
    shouldShowOfflineBanner(user, gatewayUnavailable)
  ) {
    return null;
  }

  return (
    <Alert
      variant="destructive"
      className="border-destructive/20 bg-destructive/10 rounded-none border-x-0 border-t-0 px-4 py-2"
    >
      <AlertDescription className="text-destructive flex w-full items-center justify-between gap-3">
        <span className="min-w-0">{t.workspace.modelLoadFailed}</span>
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={isRetrying}
          aria-busy={isRetrying}
          onClick={() => {
            void retry();
          }}
          className="border-destructive/30 text-destructive hover:bg-destructive/10 hover:text-destructive dark:hover:bg-destructive/10 h-7 bg-transparent px-3 text-xs shadow-none dark:bg-transparent"
        >
          {isRetrying
            ? t.workspace.modelLoadRetrying
            : t.workspace.modelLoadRetry}
        </Button>
      </AlertDescription>
    </Alert>
  );
}
