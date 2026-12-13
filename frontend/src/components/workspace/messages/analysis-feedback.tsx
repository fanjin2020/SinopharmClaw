"use client";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { fetch as fetchWithAuth } from "@/core/api/fetcher";
import { getBackendBaseURL } from "@/core/config";

export function AnalysisFeedback({ context }: { context: unknown }) {
  const [show, open] = useState(false);
  const [text, edit] = useState("");
  const [status, set] = useState<"ready" | "pending" | "error" | "done">(
    "ready",
  );
  if (
    !context ||
    typeof context !== "object" ||
    !("feedback_id" in context) ||
    typeof context.feedback_id !== "string" ||
    !context.feedback_id
  )
    return null;
  const id = context.feedback_id;
  if (status === "done")
    return (
      <span className="text-muted-foreground self-center text-xs">
        已收到反馈
      </span>
    );
  async function send(rating: "good" | "wrong" | "suggest") {
    if (status === "pending") return;
    set("pending");
    try {
      // 仅发送本人主动填写的建议，不附带上下文、答案或来源数据。
      const res = await fetchWithAuth(
        getBackendBaseURL() +
          "/api/v1/analysis/feedback/" +
          encodeURIComponent(id),
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            rating,
            suggestion: rating === "good" ? "" : text.trim(),
          }),
        },
      );
      set(res.ok ? "done" : "error");
    } catch {
      set("error");
    }
  }
  return (
    <div className="max-w-full space-y-1">
      <Button
        variant="ghost"
        size="sm"
        aria-expanded={show}
        onClick={() => open(!show)}
      >
        问答反馈
      </Button>
      {show && (
        <fieldset
          disabled={status === "pending"}
          className="bg-background max-w-md space-y-2 rounded-lg border p-3"
        >
          <p className="text-muted-foreground text-xs">
            建议由管理员审核，请勿填写个人信息或业务数值。
          </p>
          <Input
            aria-label="业务用语或纠正建议"
            placeholder="补充业务用语或纠正建议（选填）"
            maxLength={100}
            value={text}
            onChange={(e) => edit(e.target.value)}
          />
          <div className="flex flex-wrap gap-1">
            <Button
              size="sm"
              variant="outline"
              onClick={() => void send("good")}
            >
              有帮助
            </Button>
            <Button
              size="sm"
              variant="outline"
              onClick={() => void send("wrong")}
            >
              需要纠正
            </Button>
            <Button
              size="sm"
              disabled={!text.trim()}
              onClick={() => void send("suggest")}
            >
              建议别名
            </Button>
          </div>
          {status === "error" && (
            <p role="alert" className="text-destructive text-xs">
              提交失败，请检查是否已有反馈或权限已变更。
            </p>
          )}
        </fieldset>
      )}
    </div>
  );
}
