# 基础扩展示例

该示例演示扩展声明、工具统计、运行时钩子和网关侧资源。

## 安装

在仓库根目录安装示例，并按扩展的配置要求启用。

```bash
make extension-install SOURCE=./examples/sinopharm-extension-example
```

## 使用

检查 `pyproject.toml` 的扩展入口和本目录的实现。把所需能力拆成清晰的工具、路由或中间件，再分别验证。
