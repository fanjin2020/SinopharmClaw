# SinopharmClaw

SinopharmClaw 是基于 DeerFlow v2.2.0 的企业智能体工作台。使用者可以与模型对话、创建自定义智能体、调用授权工具，并在同一工作台查看对话和生成的报告。

当前源码包含中文版工作区、直接打开设置的侧栏入口、自定义智能体管理和应用账号管理。人力系统的组织与员工同步、分级授权和业务取数需要对接集团提供的接口。

<a id="quick-start"></a>

## 快速启动

准备 Git、Docker Compose 和 Make。首次运行 `make setup`，按向导填写模型接入参数与运行模式。生成的 `config.yaml`、`extensions_config.json` 和 `.env` 是本机配置。

```bash
make setup
make doctor
make up
```

默认从 `http://127.0.0.1:2026` 打开工作台。以启动日志和本机 `.env` 中的监听端口为准。使用 `make down` 停止容器服务。

<a id="option-2-local-development"></a>

## 本地开发

源码开发需要 Python 3.12 及以上版本、uv、Node.js 22 及以上版本，以及项目锁定的 pnpm 10.26.2。

```bash
make config
make install
make dev
```

`make dev` 启动网关、前端及统一代理。运行前需要在 `config.yaml` 里配置可用模型。安装、环境变量和各运行方式见[安装说明](Install.md)。

<a id="configuration"></a>

## 账号、智能体和存储

- 在 `config.yaml` 里配置模型、认证、工具和沙箱。可从 [config.example.yaml](config.example.yaml) 查字段与示例。
- `agents_api.enabled` 控制自定义智能体管理。启用后，在工作区的「智能体」中新建，并按用途配置指令及工具。
- 管理员在「设置 → 用户管理」查看已有账号并启用或停用。`auth.local.allow_registration` 控制本地自助注册。企业身份提供方通过 OIDC 接入，见[单点登录配置](backend/docs/SSO.md)。
- 单机部署可使用 SQLite。数据库的 `sqlite_dir` 相对网关工作目录解析，主库文件名为 `deerflow.db`。应用也支持配置 PostgreSQL。见[后端配置](backend/docs/CONFIGURATION.md)。

<a id="custom-sandbox-image"></a>

## 自定义沙箱镜像

需要定制沙箱依赖时，构建与当前沙箱提供方兼容的镜像，再在 `config.yaml` 中填写对应的镜像配置。先验证文件读写、命令执行和资源回收，再开放给业务账号使用。镜像及提供方参数见[沙箱配置](backend/docs/CONFIGURATION.md)。

## 项目目录

| 目录 | 用途 |
| --- | --- |
| [backend](backend/README.md) | 网关、智能体运行时、数据库、账号与权限 |
| [frontend](frontend/README.md) | 工作区、登录、设置和对话界面 |
| [examples](examples/README.md) | 工具、知识库、工作流及其他扩展示例 |
| [deploy/helm](deploy/helm/deer-flow/README.md) | Kubernetes 部署 |
| [backend/docs](backend/docs/README.md) | 认证、配置和后端技术文档 |

## 来源和许可

SinopharmClaw 从 DeerFlow v2.2.0 派生。项目保留上游版权和 MIT 许可证。[上游版本](https://github.com/bytedance/deer-flow/tree/v2.2.0) · [许可证](LICENSE)
