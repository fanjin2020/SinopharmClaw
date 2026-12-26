"use client";

import { useQueryClient } from "@tanstack/react-query";
import { BellRing, Send } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { directoryApi } from "@/core/organization/directory";

import type { AlertWebhookInfo } from "./types";

export function AlertWebhookDrawer({ info }: { info?: AlertWebhookInfo }) {
  const queryClient = useQueryClient();
  const [savingWebhook, setSavingWebhook] = useState(false);
  const [testingWebhook, setTestingWebhook] = useState(false);
  const [channelDraft, setChannelDraft] = useState<
    "feishu" | "wecom" | "generic"
  >();
  const [webhookUrl, setWebhookUrl] = useState("");
  const [enabledDraft, setEnabledDraft] = useState<boolean>();

  const webhookEnabled = enabledDraft ?? info?.enabled ?? false;
  const webhookChannel = channelDraft ?? info?.channel ?? "feishu";

  async function handleSaveWebhook() {
    setSavingWebhook(true);
    try {
      await directoryApi("system/alert-webhook", "PUT", {
        enabled: webhookEnabled,
        channel: webhookChannel,
        url: webhookUrl.trim(),
      });
      setWebhookUrl("");
      await queryClient.invalidateQueries({
        queryKey: ["admin-home-ops-health"],
      });
      toast.success("运维告警 Webhook 已保存");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "保存告警配置失败");
    } finally {
      setSavingWebhook(false);
    }
  }

  async function handleTestWebhook() {
    setTestingWebhook(true);
    try {
      await directoryApi("system/alert-webhook/test", "POST");
      await queryClient.invalidateQueries({
        queryKey: ["admin-home-ops-health"],
      });
      toast.success("测试告警已发送，请在飞书/企微群查收");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "测试告警发送失败");
    } finally {
      setTestingWebhook(false);
    }
  }

  return (
    <details className="rounded-lg border p-3 text-xs">
      <summary className="flex cursor-pointer items-center justify-between gap-2 font-medium">
        <span className="flex items-center gap-1.5">
          <BellRing size={14} className="text-teal-600" />
          飞书 / 企微运维告警 Webhook 配置
        </span>
        <span className="text-muted-foreground">
          {info?.configured
            ? `${info.enabled ? "已启用" : "已暂停"} · ${info.masked_url}${info.last_status ? ` · 最近：${info.last_status}` : ""}`
            : info?.available === false
              ? "告警配置暂不可用"
              : "未配置"}
        </span>
      </summary>
      <div className="mt-3 grid gap-2 md:grid-cols-[10rem_minmax(0,1fr)_auto]">
        <select
          aria-label="告警通道类型"
          className="bg-background h-9 rounded-md border px-2"
          value={webhookChannel}
          onChange={(e) =>
            setChannelDraft(e.target.value as "feishu" | "wecom" | "generic")
          }
        >
          <option value="feishu">飞书机器人</option>
          <option value="wecom">企业微信机器人</option>
          <option value="generic">通用 Webhook</option>
        </select>
        <Input
          aria-label="Webhook 地址"
          placeholder={
            info?.configured
              ? "留空保留现有地址，或粘贴新 https:// Webhook 地址"
              : "粘贴飞书/企微群机器人 https:// Webhook 地址"
          }
          value={webhookUrl}
          onChange={(e) => setWebhookUrl(e.target.value)}
        />
        <div className="flex flex-wrap items-center gap-2">
          <label className="flex items-center gap-1.5 whitespace-nowrap">
            <input
              type="checkbox"
              checked={webhookEnabled}
              onChange={(e) => setEnabledDraft(e.target.checked)}
            />
            自动推送
          </label>
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={savingWebhook}
            onClick={() => void handleSaveWebhook()}
          >
            {savingWebhook ? "保存中…" : "保存配置"}
          </Button>
          <Button
            type="button"
            size="sm"
            variant="secondary"
            disabled={testingWebhook || !info?.configured}
            onClick={() => void handleTestWebhook()}
          >
            <Send size={13} />
            {testingWebhook ? "发送中…" : "测试告警"}
          </Button>
        </div>
      </div>
    </details>
  );
}
