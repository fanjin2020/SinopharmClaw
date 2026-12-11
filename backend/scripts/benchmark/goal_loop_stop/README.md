# 目标续跑触顶评估

本评估观察目标型任务达到循环硬上限后的用户提示、停止原因和状态保持。探针记录结果 JSON，回归测试检查停止条件与后续恢复路径。

```bash
uv run --locked python -m scripts.benchmark.goal_loop_stop --output goal-loop-stop.json
uv run --locked pytest tests/test_goal_loop_stop_probe.py tests/test_goal_worker.py -q
```
