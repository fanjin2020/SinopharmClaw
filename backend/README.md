# SinopharmClaw 后端

[运行职责与复测方法](../docs/review24-followup-20261226.md)记录请求准入、目标续跑、终态回收和图片依赖检查。修改相关代码前请阅读[运行时约定](docs/backend-runtime-contracts.md)。

[升级前检查和恢复演练](../docs/enterprise-remediation-20261214.md)涵盖生产标志、隔离沙箱、按应用配置数据库目标、账号分页、薪酬期间和网关监控。开发联调也应优先设置 `SC_DATA_TARGETS`。

已分配智能体的列表与详情通过 assigned_skills 返回只读技能摘要。网关从授权记录取得创建者，按接收者的技能权限筛选。运行时将已绑定的自定义技能作为本轮用户资料处理。数据库授权、文件访问与个人技能管理继续使用当前账号。

后端提供 FastAPI 网关和智能体运行时。网关负责认证、账号管理、会话和模型接口，并提供扩展入口。智能体在共享运行时内读取会话状态，按权限调用工具并回传运行事件。

## 人力查询和文件导出

- 数据库智能体在 `database_capabilities` 下保存 `auto_route`、`general_chat`、`data_query`、`skill_guidance`、`report_history` 和 `export_formats`。已绑定的连接和当前账号组织授权仍由网关核验。
- 综合报告使用 `query_hr_database(action="profile")`。查询在同一个有效主职快照中分批汇总。需要完整的 29 列，调用方不能直接指定 SQL。期间变动另用 `movement`。
- `GET /api/threads/{thread_id}/report?message_id=...&format=pdf` 支持 `pdf`、`docx`、`xlsx`。只处理当前会话中可见、成功完成的回答，复核智能体授权和导出格式。图表仅来自该运行在回答前已取得的单份完整汇总，找不到可核对的快照时只导出正文。
- 安装依赖后重启网关。Docker 镜像已包含文泉驿中文字体。其他环境可将 `SC_REPORT_FONT` 指向可读的中文 TrueType 字体。历史回答导出保留原统计日期，不对业务库重新取数。

## 目录

| 目录 | 职责 |
| --- | --- |
| `app/gateway/` | HTTP 接口、身份校验和运行服务 |
| `app/channels/` | 消息渠道与会话绑定 |
| `packages/harness/sinopharm/` | 智能体、中间件、模型、工具、沙箱和持久化 |
| `packages/extension-api/` | 第三方扩展的接口契约 |
| `tests/` | 离线回归、接入验证和并发测试 |

## 启动和验证

在仓库根目录准备配置，再进入后端目录启动网关。环境需要 Python 3.12 及以上版本和 uv。

```bash
make config
cd backend
uv sync --locked
make dev
```

```bash
make test
make test-blocking-io
make lint
```

## 应用数据

网关的账号、会话和运行记录可保存在 SQLite 或 PostgreSQL。单机 SQLite 文件名为 `deerflow.db`。登录账号由 `users` 保存，用户偏好通过 `user_preferences` 按账号关联。角色用于资源和工具授权，业务接口仍应按当前用户核验数据范围。

数据库结构通过 Alembic 迁移管理。接口、配置和认证方式见[后端文档](docs/README.md)及[开发约定](AGENTS.md)。

人力查询使用当前登录账号的公司授权和智能体已保存的数据源。外部 PostgreSQL 视图必须为授权范围内的每个公司编码提供唯一有效映射。一次查询中的映射校验、明细和统计共用同一个只读快照。遇到缺失或重复映射时，先核对视图里的公司编码、类型和有效状态，再重新查询。

## 应用调度与技能选择

网关使用本地字符特征模型在当前授权目录中筛选智能体和技能。内置模型无需额外服务，新增的训练样本及模型版本保存在系统库中。使用 Alembic 迁移到 0063_intelligent_dispatch，重启网关后检查管理员的调度测试和普通账号的工作台。详见[调度操作指南](../docs/INTELLIGENT_DISPATCH_ZH.md)。
