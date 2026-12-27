export type ScheduledTaskStatus =
  | "enabled"
  | "paused"
  | "running"
  | "completed"
  | "failed"
  | "cancelled";

/** 正在等待、开始或运行的事件发生状态。 */
export type ScheduledTaskActiveRunStatus = "queued" | "launching" | "running";

export type ScheduledTask = {
  id: string;
  thread_id: string | null;
  context_mode: "fresh_thread_per_run" | "reuse_thread";
  assistant_id: string | null;
  title: string;
  /** 用户的任务指令与存储的完全相同。 从未包含停止规则。 */
  prompt: string;
  schedule_type: "once" | "cron" | "interval";
  schedule_spec: Record<string, unknown>;
  timezone: string;
  status: ScheduledTaskStatus;
  next_run_at: string | null;
  last_run_at: string | null;
  last_run_id: string | null;
  last_thread_id: string | null;
  last_error: string | null;
  run_count: number;
  goal_objective?: string | null;
  max_runs?: number | null;
  end_at?: string | null;
  /** 创建任务的对话。 null 用于页面上创建的任务。 */
  origin_thread_id?: string | null;
  standing_notes?: string[] | null;
  /** 用户的"停止当."规则，存储在自己的一栏。 */
  stop_condition?: string | null;
  /** 另有一自有的飞舒集团。个人通知不变。 */
  notification_group_connection_id?: string | null;
  /** 启动的预定运行数计为 `max_runs` (不包括审判运行数)。 */
  automatic_runs_used?: number;
  /**
   * 任务是等待/ 启动/ 运行的发生。 重复的任务在持续发生时会保留
   * `status: "enabled"`, 所以“ 活动的东西吗 ” 也必须读取此字
   * 段( 见 `isTaskBusy` / `hasActiveRun` )。
   */
  active_run_status?: ScheduledTaskActiveRunStatus | null;
  created_at: string;
  updated_at: string;
};

type ActiveRunFields = Pick<ScheduledTask, "status" | "active_run_status">;

/** 跑步是开始或运行(不仅仅是排队). */
export const isTaskBusy = (task: ActiveRunFields): boolean =>
  task.status === "running" ||
  task.active_run_status === "launching" ||
  task.active_run_status === "running";

/** 任何运行都会被排队，开始或运行。 */
export const hasActiveRun = (task: ActiveRunFields): boolean =>
  task.status === "running" || task.active_run_status != null;

// 判断结果最后是:目标评价员，或主机在目标被击倒时
// (见 `stand_down_reason` ).
export type ScheduledGoalVerdict = {
  satisfied?: boolean;
  blocker?: string;
  relied_on_assumption?: boolean;
  stand_down_reason?: string;
  /** 评估者的自由文本理由。仅显示在"细节"后。 */
  reason?: string;
  /** 额外转弯智能体在这次跑步中，达到目标。 */
  continuations?: number;
};

export type ScheduledTaskRun = {
  report_receipt?: {
    issue?: string;
    revision?: number;
    month?: string;
    end_month?: string | null;
    comparison?: string;
    proof?: string;
    status?: string;
    deliveries: { scope: "personal" | "group"; status: string }[];
  };
  id: string;
  task_id: string;
  thread_id: string;
  run_id: string | null;
  scheduled_for: string;
  trigger: "scheduled" | "manual";
  status:
    | "queued"
    | "launching"
    | "running"
    | "success"
    | "unmet"
    | "failed"
    | "skipped"
    | "interrupted";
  error: string | null;
  goal_objective?: string | null;
  goal_verdict?: ScheduledGoalVerdict | null;
  stop_requested_run_id?: string | null;
  attempt_count: number;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
  /** 发射的预定运行次数，计为安全盖。 null 用于试验和从未发射的行。 */
  run_number?: number | null;
  total_tokens?: number | null;
  /** 智能体最后回覆的一行。以克号结尾的一行主入行会随后附列表。 */
  summary?: string | null;
};

export type ThreadScheduledTask = ScheduledTask & {
  thread_relation: "origin" | "reuse" | "run";
  thread_run: {
    run_number: number | null;
    trigger: "scheduled" | "manual";
    scheduled_for: string;
    status: ScheduledTaskRun["status"];
  } | null;
};

export type ScheduledTaskTriggerResult = {
  id: string;
  triggered: boolean;
  outcome?: "launched" | "queued";
  /** True,当跑道已经等待，所以没有增加审判。 */
  existing?: boolean;
  thread_id?: string | null;
};

/** 履历的可选正文:新的安全盖。 `null` 清除了该封。 */
export type ScheduledTaskRenewal = {
  max_runs?: number | null;
  end_at?: string | null;
};

/** 预定发射的用户语言部分，在跑跑的人文信息上进行。 */
export type ScheduledOrigin = {
  task_id: string;
  task_run_id: string;
  trigger: "scheduled" | "manual";
  run_number: number | null;
  scheduled_for: string;
  timezone: string;
  /** 发射时间在本领域存在之前没有记录。 */
  schedule_type: ScheduledTask["schedule_type"] | null;
  task_title: string;
  instructions: string;
  stop_condition: string | null;
  standing_notes: string[];
};
