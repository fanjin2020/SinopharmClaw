# 合成检索扩展示例

使用固定语料演示检索工具产物、结构化命中和引用展示。

## 安装

在仓库根目录安装示例，并按扩展的配置要求启用。

```bash
make extension-install SOURCE=./examples/sinopharm-extension-retrieval
```

## 使用

通过两个角色分别查询已授权和其他范围的材料。验证命中结果、引用来源和空结果行为。

## 验证

从 `backend` 目录运行对应回归测试。

```bash
uv run pytest tests/test_retrieval_plugin_artifacts.py -q
```
