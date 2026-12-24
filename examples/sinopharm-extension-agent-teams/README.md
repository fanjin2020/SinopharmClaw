# 智能体团队协作扩展

该扩展支持团队任务、协作状态和成员之间的委派。

## 安装

在仓库根目录安装示例，并按扩展的配置要求启用。

```bash
make extension-install SOURCE=./examples/sinopharm-extension-agent-teams
```

## 使用

创建测试团队后发起一次协作任务。核对各成员的可见状态、团队执行记录及引用回查。业务运行应保留实际任务的归属和权限。

## 验证

从 `backend` 目录运行对应回归测试。

```bash
uv run pytest tests/test_agent_teams_plugin.py tests/test_extension_agent_runs.py tests/test_plugin_tools.py -q
```
