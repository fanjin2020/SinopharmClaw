# 后端运行阶段与故障复测

本次改动保持 Web、Worker、前端的部署分工。没有数据库迁移，没有调整账号授权、模型选择和业务技能查询范围。旧客户端仍从原入口调用。

## 按运行顺序定位

| 原入口 | 现在从哪里排查 | 必须保留的行为 |
|---|---|---|
| `_gateway_lifespan` | 网关配置、预热、后台任务、退出清理 | 服务角色决定启动哪些任务。运行环境或管理员初始化失败也要收尾预热。后台任务先退，再释放浏览器与记忆，最后退出运行环境 |
| `langgraph_runtime` | 存储初始化、扩展服务、线程仓库和运行恢复 | 保留原资源注册次序，退出时按依赖关系关闭 |
| `browser_stream` | 权限检查、连接租约、输入与帧发送 | 写权限与会话所有权都要校验。配置异常、断线或清理错误时恢复原用户上下文 |
| `_assemble_lead_agent` | 单次创建的 `_LeadAgentBuilder` | 审核技能授权，解析本次模型，再按受限、引导或标准模式装配。禁止跨请求复用对象 |
| `build_middlewares` | 会话、路由、运行上限和组合阶段 | 中间件执行顺序不能因拆分改变 |
| `_stream_turn` | 初始化与本轮 `_TurnEvents` | 消息分片和快照使用同一份去重状态，避免重复计费和重复发送内容 |
| `task_tool` | 准备委派、轮询、终态回执 | 执行器构造或提交失败时也关闭记录器。取消任务后核对尾部用量，保持工具说明和可见参数 |
| `_aexecute_admitted` | 子图配置、上下文、关流、正常结算和轮次上限恢复 | 线程标识从上下文传递，不覆盖子图检查点。先关流再释放沙箱。达到上限只保留可用片段，模型失败仍为失败 |
| `_apply_updates` | 过期复核、新增、替换和合并 | 先收集变动，再按容量与合并规则提交。过期清理、有效期延长及合并日志不得写入记忆正文和模型理由 |

## 离线回归

在已安装开发依赖的 `backend` 目录执行下列命令。所有失败用例应保留原始异常类型，测试超时标准不随机器性能调整。

```sh
uv run ruff check .
uv run ruff format --check .
uv run python scripts/check_image_imports.py
uv run pytest -q tests/test_runtime_stage_contracts.py tests/test_browser_router.py tests/test_gateway_lifespan_shutdown.py tests/test_scheduler_shutdown_timeout.py tests/test_subagent_batch_shutdown_timeout.py
uv run pytest -q tests/test_task_tool_core_logic.py tests/test_memory_consolidation.py tests/test_memory_staleness_review.py tests/test_image_import_policy.py
uv run pytest -q tests/blocking_io
```

- 运行阶段测试检查九个入口的参数名与顺序，并逐文件核查辅助函数长度。行数按 Python 语法树从函数定义行至最后一条语句计算，嵌套函数也计入。阈值用于标记需要人工复查的函数。
- 故障测试分别在浏览器取配置、运行环境创建、管理员初始化、通道启动后的任务校验、子任务构造和提交阶段抛错。检查原身份恢复、退出调用次数和记录器关闭状态。
- 日志测试向记忆写入可辨认的测试内容和理由，检查成功路径与日志输出。改动只影响新生成的日志。历史日志仍需遵守原有访问和保留策略。
- 验收时另跑完整后端测试、阻塞调用检查和依赖安全检查。图片模块的导入限制只覆盖项目中可静态识别的调用，不能据此判定依赖漏洞已修复。
