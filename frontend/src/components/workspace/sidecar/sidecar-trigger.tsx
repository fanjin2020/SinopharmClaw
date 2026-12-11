"use client";

import { MessageSquareTextIcon } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { useI18n } from "@/core/i18n/hooks";

import { Tooltip } from "../tooltip";

import { useMaybeSidecar } from "./context";

export function SidecarTrigger() {
  const { t } = useI18n();
  const sidecar = useMaybeSidecar();
  const [isReconciling, setIsReconciling] = useState(false);

  if (!sidecar?.sidecarThreadId) {
    return null;
  }

  const label = sidecar.open ? t.sidecar.close : t.sidecar.open;

  const handleClick = async () => {
    if (sidecar.open) {
      sidecar.close();
      return;
    }
    // 被缓存的id可能指向侧车服务会话被删除的
    // 某位。 打开前重新平整后端。如果它已经消
    // 失，强制恢复id和这个触发器会解开(自愈)
    // 而不再打开一个死尸会话(#3555).
    setIsReconciling(true);
    try {
      const restoredThreadId = await sidecar.restoreSidecarThread({
        force: true,
      });
      if (restoredThreadId) {
        sidecar.openSidecar();
      }
    } finally {
      setIsReconciling(false);
    }
  };

  return (
    <Tooltip content={label}>
      <Button
        aria-label={label}
        className="text-muted-foreground hover:text-foreground"
        data-testid="sidecar-header-trigger"
        disabled={isReconciling}
        size="icon"
        type="button"
        variant={sidecar.open ? "secondary" : "ghost"}
        onClick={() => {
          void handleClick();
        }}
      >
        <MessageSquareTextIcon />
      </Button>
    </Tooltip>
  );
}
