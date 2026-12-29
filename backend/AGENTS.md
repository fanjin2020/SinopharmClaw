# AGENTS.md

**业务技能工坊**　工坊路由位于 `app/gateway/routers/skill_studio.py`，服务位于 `app/gateway/skill_studio`。所有取数复用 `applications.planner.authorized` 和当前账号授权。版本快照不携带作者权限。涉及该路径时回归 `tests/test_skill_studio.py`。

- `home.py` 与 `review_summary.py` 按当前权限投影目录和审批摘要。访谈允许不完整的编辑状态，保存仍校验完整草稿。建议返回前重新检查修订、指标编号与版本。
- 线上访谈仅用本地匹配。保留 `authoring_model.py` 的开关、应用与作者名单、账号模型权限检查。用替身覆盖超时、非法响应和越权提案，见 `tests/test_studio_authoring_model.py`。
- `availability.py` 按授权组织复核当期和基期，预检不能代替执行授权。`subscriptions.py` 的固定范围摘要仅存服务端，触发、取数及交付复核，范围失效不能改用动态全部授权。回归 `tests/test_studio_availability.py`、`tests/test_report_subscription_scope.py` 和 `tests/test_scheduled_report_pause.py`。

**智能体技能继承**  授权查询只通过私有属性传递创建者标识。创建者的技能只能按明确绑定、启用状态和接收者权限读取。接收者同名技能不得覆盖共享正文，不得把创建者身份传入数据库、工具、沙箱或委派任务。回归覆盖账号分配、技能激活和数据库调度。

**运行流程维护**　网关启动先登记预热资源的退出操作，再进入运行环境。浏览器连接在最外层恢复用户上下文。主智能体装配、流事件去重和子任务清理只持有本轮状态。不要将记忆正文或模型给出的复核理由写入日志。具体边界和故障复测见[后端运行阶段说明](../docs/backend-runtime-stages.md)。

## Project Overview

The LangGraph backend provides sandbox execution, persistent memory, subagent delegation, and extensible tools, isolated per thread.

Service roles and ports: [root service topology](../AGENTS.md#service-topology).

**人力调度与报告**  `sinopharm/tools/hr_routing.py` 按本轮原始问题分类，追问可参考同一会话的用户问题，权限由网关控制。`data_sources/profile.py` 只接收已限定范围的有效主职快照。`report_export.py` 仅渲染可见答复，`report_charts.py` 核验所有图表的合计。三种导出复用同一条已授权的统计快照。`report_office.py` 生成 Word 内嵌工作簿及 Excel 原生图表，修改后需检查数据引用与缓存一致。接口改动需复测 `test_hr_routing.py`、`test_hr_database_sources.py` 和 `test_report_export.py`。

**Runtime**:
修改网关启动、流式消息、子任务身份、运行记录、定时调度、MCP 或技能配置前，必须阅读[运行时完整约定](docs/backend-runtime-contracts.md)。保留进程数和存储检查、流式消息合并、发起人归属、领取与重试语义、取消后回收和配置版本隔离。


**Project structure:** The [root repository map](../AGENTS.md#repository-map)
indexes the stack. Backend code lives in `app/` (Gateway and channels),
`packages/harness/sinopharm/` (agent runtime), and `packages/extension-api/`
(public extension contracts). Tests, detailed docs, and standalone benchmarks
live in `tests/`, `docs/`, and `scripts/benchmark/` respectively. Module-local
`AGENTS.md` files describe their implementation boundaries.

## Important Development Guidelines

### Documentation Update Policy
Every code change must keep docs accurate and current: update `README.md` for
user-facing behavior and the relevant `AGENTS.md` for development changes.
`CLAUDE.md` imports `AGENTS.md`; do not edit the shim.

### 测试隔离与连接状态

- 测试收集前默认关闭 dotenv 自动发现，读取测试配置的用例仅在临时目录内显式启用。新增进程测试需核对工作目录、运行目录和测试库。
- 地址审批变更与受影响来源的版本更新、验证记录清理必须一起提交。按先来源、后验证记录的顺序写入，外部连接期间不持有来源行锁。回归执行 `test_application_database_browser.py` 和 `test_env_file.py`。

### 账号授权与数据库智能体

- 账号同时具备应用成员资格和该应用的角色才能查数据。角色管理独占资源授权，连接和字段字典不提供来源角色。回归执行 test_console_access.py，覆盖公司继承、分级管理员、跨应用拒绝、智能体维护与用量聚合。

- 应用成员资格优先于智能体名单，公司分配不裁剪数据范围。查询与历史导出复核角色、公司及技能。运行 test_business_apps.py、test_agent_account_grants.py、test_enterprise_hardening.py。

- 已发布指标共享 `applications/disclosure.py` 的披露规则。受保护值只在完整法人、独立月份的单元上发布，历史回执按披露版本复核。二维试算与精确部门下钻沿用已发布目录、字段用途和组织映射；回归执行 `test_application_disclosure.py`、`test_application_breakdowns.py` 和 `test_skill_studio.py`。

- 聊天入口仅使用当轮获准的 Skill。网关只校验访问，后台试算结果不可拼成聊天答复。本人查询暂未开放，内部读取按登录账号、有效主职与公司范围定位，只接收白名单字段或经薪资角色核验的明确月份。公开模型工具不得传入本人查询、账号或薪资行。不得将历史私密答复自动注入模型。
- 调整本人问答后运行 test_employee_questions.py、test_hr_database_sources.py 和 test_hr_routing.py，核对撤权、同名员工、无权限的下级公司及切换话题。
- 开通本地账号时员工绑定可省略。账号编辑省略任职字段表示保留，显式空值表示解除绑定并使旧会话失效。组织、角色和应用独立核验。分级管理员只能维护全部生效部门授权均在辖区内的未绑定普通账号。生产单点登录沿用有效任职核验。回归执行 test_admin_users_router.py 和 test_console_access.py。
- 账号角色和启停状态的组合变更通过 `update_account_access` 一次提交。在同一事务内检查是否还有其他在用管理员。
- 草稿和数据库智能体沿用受限工具列表。修改运行中间件时，同步核对授权、输入清理、可选脱敏、令牌预算及手动压缩。创建者可编辑的技能正文只放入当次请求视图。
- 数据源绑定、账号公司范围和查询条件由网关分别校验。修改外部组织映射或人员口径后，运行 `test_hr_database_sources.py`、`test_lead_agent_model_resolution.py` 和 `test_context_compaction.py`。

- 派生维度由 `app/gateway/applications/derived_dimensions.py` 定义。已发布规则只引用单个物理字段，规划查询时继续核验该字段的用途授权与披露限制。数值区间统一为包含下限、到达上限时进入下一段或默认类别。为新驱动开放前，须复核 SQL 参数类型、文本相等比较和接口分类结果。回归见 `tests/test_derived_dimensions.py`。

Image result URL policy: [image search guide](packages/harness/sinopharm/community/image_search/AGENTS.md).

### Backend Benchmarks

运行或修改基准测试前，先读[命令、依赖与离线要求](docs/backend-benchmarks.md)。保持默认离线，只有明确执行实测命令才使用相应服务和凭据。

## Commands

Root orchestration and extension commands live in the
[root guide](../AGENTS.md#commands-root-vs-module); run them from the repo root.
`make detect-thread-boundaries` inventories backend executor, thread and event-loop
boundaries.

后端目录下用 make，常用目标如下。

- install 安装依赖，dev 热重载，gateway 单独启网关。
- test 默认四进程离线运行，TEST_JOBS=1 串行。`make test-live` 仅在明确授权调用真实 API 时使用，手工运行对应测试需同时设置 `SINOPHARM_RUN_LIVE_TESTS=1`，test-blocking-io 检查阻塞调用。test-shard SPLITS=4 GROUP=2 按耗时分片，test-shard-durations 更新基线。
- lint 和 format 使用 Ruff，migrate-rev MSG="..." 生成 Alembic 迁移。

保留 make dev 对 SINOPHARM_HOME（默认 backend/.deer-flow）和 backend/sandbox 的预建与热重载排除，避免智能体写文件时重启网关。配置检查和迁移在根目录使用 `uv run --no-sync --project backend`，保留相对路径和已安装的可选驱动。具体约束见最近的 AGENTS.md。

## Architecture

Read-only knowledge: [contract](docs/KNOWLEDGE.md) covers independent retrieval
tools, scope intersection and extension-owned providers.

### Harness / App Split

The backend is split into two layers with a strict dependency direction:

- **Harness** (`packages/harness/sinopharm/`): Publishable agent framework package (`sinopharm-harness`). Import prefix: `sinopharm.*`. Contains agent orchestration, tools, sandbox, models, MCP, skills, config — everything needed to build and run agents.
- **App** (`app/`): Unpublished application code. Import prefix: `app.*`. Contains the FastAPI Gateway API and IM channel integrations (Feishu, Slack, Telegram, DingTalk). Feishu option clarifications can render as interactive button cards behind `channels.feishu.card_interaction_enabled` (default off); see `app/channels/AGENTS.md`.

Channel credential staging (`app/channels/credential_staging.py`) is swept on worker-thread state loads, including SQL legacy import. Only owned regular files older than 24h are removed; leave anonymous temporary files alone and keep WeChat constructors IO-free.

应用层可从 `sinopharm.*` 导入配置、模型和智能体。框架层禁止导入 `app.*`，由 `tests/test_harness_boundary.py` 在 CI 检查。

Package import hygiene: the `sinopharm.agents` and `sinopharm.subagents` package
roots expose heavyweight graph/executor entrypoints lazily. The
`sinopharm.agents:make_lead_agent` LangGraph Server entrypoint is a concrete thin
module-level function because the server resolves graph factories directly from
the module dictionary; the wrapper keeps the lead-agent and skill-cache imports
inside the function so importing the package remains lightweight. Internal
modules that only need lightweight types, config, or registries should import
the concrete submodule instead of adding eager package-root imports that pull in
the tool graph or subagent executor during state/schema imports.

`ThreadMetaStore.search()` keeps JSON filter semantics identical across memory,
SQLite, and PostgreSQL: missing differs from null, bool differs from int, and
float filters accept integer or real JSON numbers through `json_value_matches`.

### Gateway Run-Context Trust Boundary

Gate server-owned run context on both client feeds (`body.context` and
`body.config`): `merge_run_context_overrides` admits it only for `internal=True`,
while `strip_internal_context_keys` scrubs both destinations. A validated
`context.locale` (`en-US` / `zh-CN`) is a runtime-only language preference for
replies and memory writes; it never persists into checkpoint `configurable`,
and an explicit invalid/null top-level value clears a legacy preference. Treat
`disable_clarification` like `non_interactive`. Before run/state writes,
`_normalize_input_messages` rejects canonical external system/developer roles;
only `AUTH_SOURCE_INTERNAL` run input may retain them.

`contracts/ui_locales.v1.json` pins the UI/Gateway locale allowlists in tests;
DeerMem's portable map stays separate. Scheduled/MCP notification runs omit
locale; persisted owner locale is used for scheduled IM notices only.

`start_run` assigns IDs to ID-less messages before recording input or invoking
the graph; keyed retries keep those IDs stable, while the pre-stamp input
remains the idempotency identity. The record and checkpoint share IDs so
frontend reconnect can deduplicate the user's message.

## Development Workflow

### Test-Driven Development (TDD) — MANDATORY

**Every new feature or bug fix MUST be accompanied by unit tests. No exceptions.**

- Write tests in `backend/tests/` following the existing naming convention `test_<feature>.py`
- Run both offline targets before and after your change: `make test` and `make test-blocking-io`
- Tests must pass before a feature is considered complete
- For lightweight config/utility modules, prefer pure unit tests with no external dependencies
- If a module causes circular import issues in tests, add a `sys.modules` mock in `tests/conftest.py` (see existing example for `sinopharm.subagents.executor`)

Keep live tests opt-in via `SINOPHARM_RUN_LIVE_TESTS=1`; guard POSIX-only
markers with `os.name` for Windows collection.

Jina logging tests use dummy keys; the Jina redirect regression runs offline via `httpx.MockTransport` and keeps POST across temporary redirects; InfoQuest connect/read timeout is 30s, separate from crawl timeouts (`tests/test_jina_client.py`, `tests/test_infoquest_http_timeout.py`).

### Running the Full Application

项目根目录执行 `make dev` 后访问 http://localhost:2026。

- 本机 scripts/serve.sh 的 --dev、--prod 对应 make dev、make start。后台运行用 --daemon 或 make dev-daemon、make start-daemon。停止用 --stop 或 make stop，重启用 --restart 加原参数。
- Docker 开发用 scripts/docker.sh start、stop、restart，前两项也可用 make docker-start、make docker-stop。生产启动和停止用 scripts/deploy.sh、scripts/deploy.sh down 或 make up、make down。
- 单独网关在 backend 目录运行 make gateway，直连 http://localhost:8001。默认经 nginx 访问，NEXT_PUBLIC_LANGGRAPH_BASE_URL 为 /api/langgraph，NEXT_PUBLIC_BACKEND_BASE_URL 为空。

## Key Features

修改搜索时效、网页获取、文件上传、计划模式、交互策略、上下文摘要或视觉输入前，先读[相关功能完整约定](docs/backend-feature-contracts.md)。保留模型能力判断、用户输入与恢复边界、上传限制及回放兼容性。

## Code Style

- Uses `ruff` for linting and formatting
- Line length: 240 characters
- Python 3.12+ with type hints
- Double quotes, space indentation

## Documentation

配置、架构、接口、部署、文件上传、路径、上下文压缩和计划模式详见 [后端文档](docs/)。

## 应用调度

`dispatching/composition.py` 按当前调用人逐步验证来源和成员关系，`sinopharm/tools/skill_plan.py` 仅承接已绑定的只读步骤。组合历史由 `result_scope.py` 逐一检查。调度日志不记录问题原文，控制样本不绑定业务目标。调整路由、授权、样本或自动回滚时，补跑 `tests/test_dispatch_improvements.py` 和 `tests/test_router_v3.py`，同时检查 `0066_dispatch_review` 的迁移及回退。

调度算法、训练管理和会话选择位于 `app/gateway/dispatching/`。调度必须先核对当前应用与角色，再使用智能体所有者的启用技能目录。运行结果通过受信读取器传递，禁止将客户端上下文字段用作授权。修改后运行 `tests/test_light_router.py`、`tests/test_gateway_services.py` 和 `tests/test_hr_routing.py`。

### 2026-12-18 数据学习与技能交付

调度实验在 `app/enterprise/router_v3/experimental.py`。只有已获授权的目录才能参与比较，正式请求不能直接启用实验权重。`applications/learning_jobs.py` 以版本、选择和操作人隔离批次。`skill_studio/parallel.py` 在读取前和交付前复核两侧授权。修改这些路径请运行 `tests/test_evolution.py` 及原有工坊、调度、组织回归。

### 2026-12-20 离线验收与学习

复核调度、画像及工坊确认时，运行 `tests/test_review_learning.py`、`tests/test_review_delivery.py` 与原路径的回归用例。调度实验仅使用当前可见目录和已审核样本。同会话、同模板的关联题目不跨训练和盲测。新表依赖 `0072_review`。

### 2026-12-20 调度与确认集成

系统管理员主动开启行为采集和门控训练。采集不得直接生成已审样本，审批、评估、旁路、切换分别核验。候选读取本地编码器，实验路径不准覆盖正式路径。运行 `tests/test_local_dispatch_integration.py`，真实模型另设 `SC_TEST_LOCAL_BGE=1`。五库矩阵默认仅编译，真实读取需经管理接口。

### 2026-12-26 核账、回调和调度回归

`0082_review_delivery` 在 `0081_channel_webhook_inbox` 后追加费用核账表、消费心跳和隔离状态。费用更正使用管理员写锁和记录版本，不能改写用量快照或业务权限。回调使用数据库时钟和租约，人工清理要求先隔离。迁移、核账、收件箱与心跳测试分别见 `tests/test_migration_0081_channel_webhook_inbox.py`、`tests/test_billing_reconciliation.py`、`tests/test_delivery_review.py` 和 `tests/test_gateway_health.py`。

离线回归由 `app/enterprise/router_v3/case_replay.py` 检查审核目标与只读工坊结果。正式旁路只比较计划。手动和自动发布共用 `rollout.comparison_stats`，缺少结果不能记为成功。学习任务保留允许发送的粗粒度提示，任务恢复与批次复用见 `tests/test_profile_snapshot.py`，回滚与门禁见 `tests/test_review_dispatch.py`。

### 2026-12-27　应用、工坊与管理流程

- 工坊交接与单月追问复用当前应用、智能体、技能和实时权限。重试、订阅和导出都不能把过期交接号当作授权。回归状态、时间范围、同源取数分别测试。
- 智能学习保持结构版本和并发写保护的区别。例行核验不应导致工作簿无效。跨应用联合指标必须按对应版本的依赖范围复核。
- 调度评估需区分规则命中和实际排序。保留人工上线及撤权复核。补选与用户反馈不能直接成为正确标签。
- 批量业务角色、单项申请和审计时间线由网关按账号复核。厂商差异记录不直接更改费用快照。新增表和工坊交接列通过 0084_feature_reviews 迁移，验证用例在 tests/test_feature_reviews_migration.py。
