import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
} from "react";

import { useCommittedRef } from "@/core/use-committed-value";

import { computeNextSubtask, subtaskNotification } from "./subtask-update";
import type { Subtask } from "./types";

export interface SubtaskContextValue {
  tasks: Record<string, Subtask>;
  // 总是反射最新的 `tasks` (渲染时更新). `updateSubtask`
  // 通过这个读取/写出而不是关闭快照，这样Aync callers
  // e.g. 后解回填合并到当前状态，而不是 stale state.
  tasksRef: React.RefObject<Record<string, Subtask>>;
  setTasks: (tasks: Record<string, Subtask>) => void;
}

export const SubtaskContext = createContext<SubtaskContextValue>({
  tasks: {},
  tasksRef: { current: {} },
  setTasks: () => {
    /* noop */
  },
});

export function SubtasksProvider({ children }: { children: React.ReactNode }) {
  const [tasks, setTasks] = useState<Record<string, Subtask>>({});
  const tasksRef = useCommittedRef(tasks);
  // 将每个变形物的参考文献都用Aync调回读取回填
  // `.then` 从未看到过一幅被扭曲的地图。
  return (
    <SubtaskContext.Provider value={{ tasks, tasksRef, setTasks }}>
      {children}
    </SubtaskContext.Provider>
  );
}

export function useSubtaskContext() {
  const context = useContext(SubtaskContext);
  if (context === undefined) {
    throw new Error(
      "useSubtaskContext must be used within a SubtaskContext.Provider",
    );
  }
  return context;
}

export function useSubtask(id: string) {
  const { tasks } = useSubtaskContext();
  return tasks[id];
}

export function useUpdateSubtask() {
  const { tasksRef, setTasks } = useSubtaskContext();
  const shouldNotifyAfterRenderRef = useRef(false);
  // 不得道具:必须在每次渲染后运行，以便在渲染过程中检查取看器。
  useEffect(() => {
    if (!shouldNotifyAfterRenderRef.current) {
      return;
    }
    shouldNotifyAfterRenderRef.current = false;
    setTasks({ ...tasksRef.current });
  });

  const updateSubtask = useCallback(
    (task: Partial<Subtask> & { id: string }) => {
      // 通过参考读取“最新状态 ”, 绝不是 `tasks` 缩写。
      // 否则， 飞机内 fetchSubtaskSteps (.
      // updateSubtask ) 解决延迟将写出一张站点地图、 乱
      // 划 SSE 步骤/ 状态以及同时添加的双子任务#3779 )。
      const current = tasksRef.current;
      const { next, becameTerminal, changed } = computeNextSubtask(
        current[task.id],
        task,
      );

      current[task.id] = next;

      // 门在实际状态变化上，而不仅仅是外地存在。终端 ToolMessage
      // 每 MessageList 个都重新铺放，并始终携带
      // modelName /使用，所以，一个站点检查将 setTasks (
      // {.})每个站点都有新的参考——无限环路。 `subtaskNotification`
      // 通过延迟(后递)路径，通过终端过渡并跳过。
      // 完全不重复。
      const notify = subtaskNotification(task, { becameTerminal, changed });
      if (notify === "eager") {
        setTasks({ ...current });
      } else if (notify === "deferred") {
        shouldNotifyAfterRenderRef.current = true;
      }
    },
    [tasksRef, setTasks],
  );

  return updateSubtask;
}
