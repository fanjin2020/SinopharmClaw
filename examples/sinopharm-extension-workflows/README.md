# 脚本工作流扩展

扩展提供脚本工作流的版本保存、执行、运行恢复和人工审核入口。

## 安装

在仓库根目录安装示例，并按扩展的配置要求启用。

```bash
make extension-install SOURCE=./examples/sinopharm-extension-workflows
```

## 使用

先建立一个小型离线工作流并保存版本，记录运行 ID 和检查点。模拟中断后验证恢复操作、审批状态及已生成产物。

## 验证

从 `backend` 目录运行对应回归测试。

```bash
uv run pytest tests/test_workflow_plugin.py -q
```
