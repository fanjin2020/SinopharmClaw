# SinopharmClaw 后端

后端提供 FastAPI 网关和智能体运行时。网关负责认证、账号管理、会话和模型接口，并提供扩展入口。智能体在共享运行时内读取会话状态，按权限调用工具并回传运行事件。

## 目录

| 目录 | 职责 |
| --- | --- |
| `app/gateway/` | HTTP 接口、身份校验和运行服务 |
| `app/channels/` | 消息渠道与会话绑定 |
| `packages/harness/deerflow/` | 智能体、中间件、模型、工具、沙箱和持久化 |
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
