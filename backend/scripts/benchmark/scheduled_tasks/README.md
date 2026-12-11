# 定时任务网关演练

使用合成任务验证创建计划、到时触发、持久化、恢复和通知。按实际配置启动测试网关后，在 `backend` 目录检查命令入口。

```bash
uv run --no-sync python -m scripts.benchmark.scheduled_tasks --help
```

`plan` 生成演练计划，`run-live` 使用指定网关执行，`recheck-budget` 校验已有记录。验收以对应执行记录和投递状态为准。
