# 文本清单分类扩展

分类工具面向文本清单，返回可供后续流程使用的分类结果。

## 安装

在仓库根目录安装示例，并按扩展的配置要求启用。

```bash
make extension-install SOURCE=./examples/sinopharm-extension-jev-classify
```

## 使用

在测试账号中提供小规模文本清单，核对分类数量、顺序和错误处理。真实运行需要为提供方配置可用的端点和模型。

## 验证

从 `backend` 目录运行对应回归测试。

```bash
uv run pytest tests/test_jev_classify_extension.py
```
