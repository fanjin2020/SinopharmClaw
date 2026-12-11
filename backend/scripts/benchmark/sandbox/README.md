# 沙箱运行评估

基准程序测量沙箱创建、首个工具调用、资源占用和回收。对照组应使用相同镜像、并发度、超时及工具请求。

```bash
uv run python scripts/benchmark/sandbox/bench_provider.py --help
uv run python scripts/benchmark/sandbox/summarize.py --help
```

给同一轮采样使用相同的运行标识。汇总时核对成功行数和语义结果，并记录启动失败、超时或未使用的预热实例。
