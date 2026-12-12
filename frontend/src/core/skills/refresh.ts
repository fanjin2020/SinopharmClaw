import type { QueryClient } from "@tanstack/react-query";

// 技能卡片、智能体设置和共享会话读取不同接口。按前缀同时刷新列表和详情。
export function refreshSkillViews(client: QueryClient) {
  return Promise.all([
    client.invalidateQueries({ queryKey: ["skills"] }),
    client.invalidateQueries({
      queryKey: ["capabilities", "installations", "skills"],
    }),
    client.invalidateQueries({ queryKey: ["agents"] }),
  ]);
}
