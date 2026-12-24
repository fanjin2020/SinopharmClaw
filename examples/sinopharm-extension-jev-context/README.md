# 上下文裁剪扩展

该示例在受控范围内缩减上下文，降低重复提示内容带来的开销。

## 安装

在仓库根目录安装示例，并按扩展的配置要求启用。

```bash
make extension-install SOURCE=./examples/sinopharm-extension-jev-context
```

## 使用

用同一份测试对话比较启用前后的上下文，并检查缓存命中、裁剪边界及模型返回。配置与有效范围见本目录的扩展清单。

## 验证

从 `backend` 目录运行对应回归测试。

```bash
uv run pytest tests/test_jev_context_extension.py
```
