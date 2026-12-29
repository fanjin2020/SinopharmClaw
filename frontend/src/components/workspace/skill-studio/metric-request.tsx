import { useState } from "react";

import { Button } from "@/components/ui/button";

import { field } from "./fields";

// 当前没有向管理员提交新口径的接口。只供作者整理申请，不自动复制访谈和试跑数据。
export function MetricRequest() {
  const [message, setMessage] = useState(
    "申请补充业务指标\n应用和用途：\n所需指标及业务定义：\n统计期间、分组和单位：",
  );
  const [notice, setNotice] = useState("");
  return (
    <details className="space-y-2 rounded-lg border p-3 text-sm">
      <summary className="cursor-pointer font-medium">申请补充指标</summary>
      <p>
        填写业务定义后，将申请交给应用管理员。请勿填写个人信息或实际数据。审核通过后可回到本草稿添加指标。
      </p>
      <label className="block">
        指标申请说明
        <textarea
          rows={5}
          maxLength={1000}
          className={field}
          value={message}
          onChange={(event) => {
            setMessage(event.target.value);
            setNotice("");
          }}
        />
      </label>
      <Button
        type="button"
        size="sm"
        variant="outline"
        disabled={!message.trim()}
        onClick={async () => {
          try {
            await navigator.clipboard.writeText(message);
            setNotice("已复制，请自行交给应用管理员。");
          } catch {
            setNotice("复制失败，请选中上方文字手动复制。");
          }
        }}
      >
        复制申请说明
      </Button>
      {notice && <p role="status">{notice}</p>}
    </details>
  );
}
