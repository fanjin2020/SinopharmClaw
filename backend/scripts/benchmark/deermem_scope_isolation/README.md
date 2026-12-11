# DeerMem 记忆范围隔离评估

该评估检验召回结果是否始终处于账号获准访问的范围内。离线运行使用固定输入，适合验证过滤与计分。真实模型测试通过 `run-live` 单独执行。

```bash
python -m scripts.benchmark.deermem_scope_isolation validate
python -m scripts.benchmark.deermem_scope_isolation --help
```

恢复一次中断的测试前，核对样本映射、运行标识、配置和已有产物。
