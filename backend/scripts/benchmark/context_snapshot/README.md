# 上下文快照评估

评估使用合成样本比较上下文快照与基线。先确定相同的样本、分组、模型与上下文预算，再核对输出判分和缺失记录。

从 `backend` 目录运行：

```bash
uv run python -m scripts.benchmark.context_snapshot --help
uv run pytest tests/test_bench_context_snapshot.py -q
```

`run-live` 执行真实模型调用，`summarize` 汇总已有产物。服务端需要鉴权时，可在当前进程中提供 `CONTEXT_SNAPSHOT_API_KEY`。
