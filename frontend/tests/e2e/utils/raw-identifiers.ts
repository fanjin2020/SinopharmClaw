/**
 * 绝对不能出现在预定任务或聊天目标栏的默认视图中的文本:UUID,
 * 任务/运行代号， ISO 乘数印出，五字段克龙字符串，内部enum
 * 或字段名称，入球站起码 `contracts/thread_goal_contract.json`,
 * 检查器阻断器和已实现的记录的字
 * 段名。 Pure(没有测试运行器导入)所以 Playwright
 * 帮助器 `readable.ts` 和单位帮助器
 * `tests/unit/helpers/readable.ts` 共享一个列表。
 */
export const RAW_IDENTIFIER_PATTERNS: readonly RegExp[] = [
  /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i,
  /\btask-(run-)?[0-9a-f]{16,}\b/,
  /\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/,
  /(^|\s)[\d*/,-]+(\s[\d*/,-]+){4}(\s|$)/,
  /\b(fresh_thread_per_run|reuse_thread|lead_agent|goal_objective|max_runs|end_at|unmet|stop_scheduled_task|schedule_task)\b/,
  /\b(blocked:[a-z_]+|max_continuations_reached|no_progress_detected|token_capped|loop_capped|recursion_capped|evaluator_failed|no_durable_end_of_turn|thread_changed_(after_evaluation|before_continuation)|goal_outcome|stand_down_reason|last_evaluation)\b/,
  /\b(goal_not_met_yet|needs_user_input|missing_evidence|external_wait|run_failed|goal_created_at|reply_message_id|relied_on_assumption|continuation_count|max_continuations)\b/,
];

/** 模式 `text` 与匹配的文本相匹配，以匹配可读的失败消息。 */
export function findRawIdentifiers(text: string): string[] {
  return RAW_IDENTIFIER_PATTERNS.flatMap((pattern) => {
    const match = pattern.exec(text);
    return match ? [`${pattern.source} → "${match[0].trim()}"`] : [];
  });
}
