// 用户提交、业务复核和调度事件统一使用相同分类，不传递聊天或查询原文。
export const reasonLabels: Record<string, string> = {
  system: "找错系统",
  skill: "找错技能",
  conditions: "条件不对",
  metric: "口径不对",
  stale: "数据过期",
  expression: "表达不清",
};
export const ownerLabels: Record<string, string> = {
  dispatch: "调度负责人",
  metrics: "指标负责人",
  reports: "报告负责人",
};
