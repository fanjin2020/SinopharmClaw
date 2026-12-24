# 分节报告扩展

扩展为长篇报告提供章节拆分、分节生成和结果归并的工具契约。

## 安装

在仓库根目录安装示例，并按扩展的配置要求启用。

```bash
make extension-install SOURCE=./examples/sinopharm-extension-report-sections
```

## 使用

在测试会话中提供报告大纲，观察分节任务、生成结果及失败回收。保留引用来源与章节归属。

## 验证

从 `backend` 目录运行对应回归测试。

```bash
uv run pytest tests/test_report_sections_extension.py -q
```
