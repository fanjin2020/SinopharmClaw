# SinopharmClaw 前端

前端使用 Next.js、React 和 TypeScript，负责工作区、登录、会话和智能体配置。侧栏的「设置」按钮直接打开设置面板。

账号与组织维护在「管理后台」中。重新打开组织详情会读取最新记录。修改智能体设置时，保存仅提交本次更改的数据源绑定，首次或重新绑定时一并提交界面显示的追问选项。

## 开发

使用 Node.js 22 及以上版本和 pnpm 10.26.2。在 `frontend` 目录安装和启动。通过仓库根目录 `make dev` 可以同时启动后端及统一代理。

```bash
pnpm install --frozen-lockfile
pnpm dev
```

使用 `.env.example` 了解前端环境变量。开发时由 Next.js 重写规则转发 API，可按部署需要配置 `NEXT_PUBLIC_BACKEND_BASE_URL` 或 `NEXT_PUBLIC_LANGGRAPH_BASE_URL`。

<a id="project-structure"></a>

## 目录结构

| 目录                        | 内容                           |
| --------------------------- | ------------------------------ |
| `src/app/`                  | 页面、路由和服务端布局         |
| `src/components/workspace/` | 侧栏、设置、会话和智能体页面   |
| `src/core/`                 | 会话、认证、国际化与接口客户端 |
| `src/content/`              | 文档和界面使用说明             |
| `tests/`                    | 单元测试与浏览器回归           |

## 构建和测试

```bash
pnpm check
pnpm test
pnpm exec playwright install chromium
pnpm test:e2e
pnpm build
pnpm start
```

改动工作区导航时，验证桌面与移动端。详见[前端开发约定](AGENTS.md)。
