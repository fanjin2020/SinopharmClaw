# SinopharmClaw

**2026-12-29 业务技能工坊**　从「能力中心 → 业务技能工坊」查找技能、继续草稿或核对订阅范围。线上编写访谈仅用本地匹配，默认不调用模型。本批次沿用 `0084_feature_reviews`，详见[操作手册](frontend/src/handbook/studio.md)与[配置和验收](docs/skill-studio-20261217.md)。

**2026-12-26 复审整改**　该批次迁移为 `0083_billing_evidence`，部署前备份并在隔离库验证。核账、回调隔离和消费进程状态见[运维与审计](frontend/src/handbook/operations.md)，候选门禁和画像变更见[调度手册](frontend/src/handbook/agents-routing.md)与[智能学习手册](frontend/src/handbook/learning.md)。

**2026-12-20 本地集成**　[调度、聊天确认及画像性能测试](docs/sc-dispatch-integration-20261220.md)。该批次迁移为 `0073_dispatch_learning`。行为采集、本地 BGE 训练和自动切换默认关闭。模拟评估不改变生效版本。

**2026-12-20 本地修订**　[智能调度、智能学习与技能工坊逐项方案](docs/sc-review-revision-20261220.md)。新功能涉及迁移 `0072_review`。替换环境前请核对数据库版本。本次调度试验默认不参与正式回答。

**2026-12-18 试点升级**　[调度诊断与离线评估](frontend/src/content/zh/application/intelligent-dispatch.mdx) · [结构学习、依赖与部门映射](frontend/src/content/zh/application/business-metrics.mdx) · [技能创作、多期分析和跨应用对比](frontend/src/content/zh/application/skill-studio.mdx)。安装前备份数据库，该批次的迁移为 `0071_evolution`。实验模型不会自动替换生产调度。

> 2026-12-14 更新后端依赖时请按[持续集成复核](docs/enterprise-remediation-20261214.md#持续集成复核)同步锁文件并验证 JSON 兼容包。现有账号、公司授权和数据库版本保持不变。

SinopharmClaw 是基于 DeerFlow v2.2.0 的企业智能体工作台。使用者可以与模型对话、创建自定义智能体、调用授权工具，并在同一工作台查看对话和生成的报告。

当前源码包含中文版工作区、自定义智能体、应用账号管理和产品组织架构。管理员可通过网关批量导入组织，分别设置智能体使用权与账号获准查询的部门范围。

### 本次升级须知

本次补齐了组织写入审计、历史授权复核和联合查询导出留痕。旧业务结果如果缺少应用归属，请由管理员核对绑定后重新查询。现有普通会话可继续使用。生产 Compose 升级前必须准备 Redis 密钥文件并核对目录权限，详细步骤见[第二轮整改和上线检查](docs/enterprise-remediation-20261215.md#第二轮上线检查)。

用户管理已修复多公司授权账号漏显。角色管理按需获取权限，停用账号仍计入角色绑定。默认生产部署只加载四项基础服务。使用 Kubernetes 沙箱前请阅读[管理接口和分模式部署检查](docs/enterprise-remediation-20261215.md)。

启用外部数据源前按应用维护目标清单。生产网关需要隔离沙箱，前后端容器使用普通账号。更新前核对挂载目录、登录配置与备份。详见[四项整改及升级验收](docs/enterprise-remediation-20261214.md)。

业务报表由已授权的技能和已发布指标定义。系统管理员在「管理后台 → 运维与审计 → 用量统计」查看运行监控和费用管理。

### 国药云智管理入口

管理后台分为组织与账号、应用与数据、业务技能工坊、智能体与调度和运维与审计。登录后打开「操作手册」查看当前流程。先建应用、连接和数据字典，在「角色管理」为该应用定义业务权限，再到「用户管理」给账号选择应用和相应角色。

- 在「管理后台 → 组织与账号 → 用户管理」新增或修改账号时选择管理权限。系统管理员维护全部账号和全局设置。分级管理员只管理授权部门范围内的普通账号。部门节点仅在勾选“包含下级”时向下展开。应用、智能体、业务角色和数据范围分别校验。
- 「智能体与调度 → 智能体列表」按应用展示树形目录，系统管理员可新增、授权和删除智能体。管理员可在管理范围内修改名称、简介、工作指令及连续追问开关。分配使用权限不会授予修改权。普通用户在工作台维护自己的智能体。
- 系统管理员在「管理后台 → 智能体与调度 → 上下文与策略」设定历史轮数。留空为自动，填 0 关闭，1 至 500 表示保留最近若干轮。提问次数不限，单次提交仍受模型长度限制。新问题可以说“换个话题”。
- 「设置 → 运行限制」由系统管理员设定全局上限。分级管理员只能设定自身限制和默认模型。
- 「管理后台 → 运维与审计 → 用量统计」支持按公司、按账号汇总并查看单次运行。可按日期、公司、员工、账号或模型检索用量。时间采用北京时间。历史记录只显示可追溯的信息。会话经代理或转发时，请求来源可能为代理地址。用量为模型上报的累计计数，结算前请和服务商账单核对。

### 随智能体共享技能

1. 在“能力中心 → 技能 → 我的技能”查看个人技能和已启用的内置技能。“官方内置”还会列出未启用的内置项。管理员可以在这里启用技能。
2. 在技能卡片选择“配置权限”，选中自己创建的智能体并绑定。也可以在智能体设置中按名称、标识或说明搜索，批量勾选后保存。数据库智能体还需开启数据查询和技能指引。
3. 管理员通过“分配智能体给账号”或智能体卡片上的“分配权限”维护整个智能体的使用名单。已分配的账号自动继承后续绑定，无需重新安装技能。
4. 在“智能体共享技能”中按来源打开对话，通过输入框的 @ 选择技能。共享只授予使用权，薪酬数据仍要求薪资角色，并按当前账号的组织授权过滤。取消绑定、停用或撤销分配后，下一轮按最新配置校验。

安装到个人技能库不会自动绑定智能体。普通智能体选择“使用全部已启用能力”时，使用者沿用自己的技能库。明确勾选的自定义技能以只读正文参与对话，不共享创建者的文件目录、脚本、密钥或数据权限。

## 智能体与技能调度

系统管理员可在「管理后台 → 智能体管理 → 智能调度中心」试问、标注业务问题、训练、验证和启用版本。通用入口自动选择应用内有权使用的智能体，普通请求每轮重新匹配可用技能。系统管理员在「策略设置」启用组合后，可在同一轮执行 2 至 6 个已授权的只读步骤。内置示例在本机计算分类向量，无需单独启动模型服务。可选的 [SC-Router 3](docs/SC_ROUTER_V3_ZH.md) 支持本机受限规划、纠错审核、连续追问、组合查询、回归评估与异常回滚。「效果监控」分别显示线上调度量和独立验证题准确率。升级前请阅读 `0066_dispatch_review` 迁移说明。详情见[操作与验收](docs/INTELLIGENT_DISPATCH_ZH.md)和[注释校核说明](docs/COMMENT_REVIEW_ZH.md)。

## 中文产品文档

启动后从首页「文档」进入 `/zh/docs`。可直接阅读[中文文档首页](frontend/src/content/zh/index.mdx)、[架构与数据模型](frontend/src/content/zh/application/index.mdx)、[组织和账号授权](frontend/src/content/zh/application/quick-start.mdx)与[人力统计规则](frontend/src/content/zh/application/configuration.mdx)，也可下载[完整 Word 手册](frontend/public/handbook/SinopharmClaw-zh.docx)。英文技术资料仍可从 `/en/docs` 访问。

### 系统应用与智能体授权

系统管理员在「管理后台 → 系统应用管理」创建应用，指定成员和所属智能体，按应用配置多个数据库、网页和 API。智能体支持应用全员或指定账号／公司，默认使用指定名单。公司分配只决定是否可用，查询范围统一在用户管理维护。新增数据库字段先生成学习草稿，再由管理员审核字段含义及公司路径，发布后到角色管理授权。参阅[多应用问答设计与配置指南](docs/APPLICATION_INTELLIGENCE_ZH.md)。

### 智能调度和人力报告

业务问答先检查本轮选中的 Skill。手选、斜杠命令和自动调度使用当前智能体已绑定并获准的技能。缺少技能、权限或查数依据时停止。普通聊天仍由模型处理。身份介绍、个人概览和工资单不再由程序匹配问句后输出。

本人资料、本人薪酬的对话接入留待后续开发。已发布的应用指标可在满足权限的组合查询中使用，后台指标试算仍单独提供。没有接入相应能力前，绑定任意一个 Skill 都不能绕过限制。详见[本次修改与验收清单](docs/enterprise-remediation-20261216.md)。

在系统应用管理中配置人力数据源与智能体后，可单独设置普通问答、数据查询、技能、历史引用和 PDF、Word、Excel 导出。默认按本轮问题调度，解释公式、改写及导出原回答无需重查人力库。管理员可在「能力中心 → 技能 → 自定义」导出备份并删除可编辑的技能。

[人力报告技能 V3](examples/hr-organization-personnel-report-v3/SKILL.md) 提供统计口径与图表说明。试问“请按我的授权范围生成一份涵盖 29 列的人力资源图表报告”。回答完成后，可在下方预览报告并下载已开放的格式。完整统计快照可生成含专题图表的 PDF、含 12 张可编辑图表的 Word，以及带图表和汇总数据工作表的 Excel。已附统计证明的回答若无法核对原快照，网关拒绝出件。普通文本导出不附统计图。参阅[统计与导出说明](frontend/src/content/zh/application/configuration.mdx)。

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

运行后端测试时请使用独立的工作副本、运行目录和测试数据库。测试默认不向上查找 `.env`。需要指定测试配置时，可用 `SINOPHARM_ENV_FILE` 指向独立的测试文件。已经导出的进程变量仍然有效，启动前请确认它们指向测试环境。

<a id="configuration"></a>

## 账号、智能体和存储

- 新开智能体会话时优先使用有效的会话或账号模型，其次使用智能体默认模型，最后才使用列表第一项。自动选择不会写入账号偏好。
- 工作台隐藏 Token 用量。系统管理员在服务端允许用量功能并启用逐步调试时，可以展开当前对话的工具详情。数据访问仍由网关校验。
- [智能学习训练与验收手册](frontend/public/handbook/SinopharmClaw-learning-review-zh.md)以人工成本表演练从选列到试算发布的全过程。应用管理按基础与使用范围、数据连接与选表、字段与指标、质量验收四步组织。已有来源从字段审核页编辑草稿、生成和采纳建议。来源或发布口径变化后，质量用例提示重新复测。
- 应用数据治理支持发布指标的单位换算、期间汇总规则、版本化财历、关账探针、结构重映射草稿、发布差异验证、字段血缘图、术语版本引用、受控分析、账号权限预检和资产健康度。入口及示例见登录后的「系统应用与数据源」「指标中心、联合分析与学习质量」「用户管理与业务角色」。
- 外部数据库和 API 查询共用进程内预算。部署可配置 `SC_QUERY_TOTAL`、`SC_QUERY_PER_APP`、`SC_QUERY_PER_SOURCE`、`SC_QUERY_QUEUE`、`SC_QUERY_WAIT_MS`、`SC_QUERY_EXECUTION_MS` 及 `SC_QUERY_SLOW_MS`。PostgreSQL 计划估算由 `SC_QUERY_PG_EXPLAIN=1` 启用，使用普通 `EXPLAIN`。已结账缓存和草稿真数对比分别由 `SC_CLOSING_CACHE_SOURCE_IDS` 与 `SINOPHARM_SHADOW_PILOTS` 明确列出试点来源后启用。
- 在「管理后台 → 应用管理 → 数据源管理」按应用、主机和端口审批连接。验证后点「浏览并选表」即可查找并勾选表与视图，点「保存选择」后再学习结构。授权变更会清除受影响连接的验证记录，请刷新列表后重新验证。

- 在 `config.yaml` 里配置模型、认证、工具和沙箱。可从 [config.example.yaml](config.example.yaml) 查字段与示例。
- 上传 Skill 时，系统先检查安装包，再提交完整内容供模型审核。部署时可在 `skill_evolution.moderation_model_overrides` 配置审核专用的模型参数。审核异常会显示在安装结果中。
- 管理员在「设置 → 运行限制」调整单轮最长运行时间和最大步数。系统管理员在「管理后台 → 智能体与调度 → 上下文与策略」维护历史轮数。个人技能正文加载上限在「能力中心 → 技能 → Skill 上下文」设置。
- `agents_api.enabled` 控制自定义智能体管理。启用后，打开「智能体 → 新建」，用对话确定用途、服务对象和输出。可点击「生成草稿」整理当前讨论，也可在对话中继续修改。点击「预览并创建」核对名称、简介和工作指令，再点击「确认创建」。已创建的智能体可在设置中调整模型和工具。
- 使用 `agent_storage.backend: db` 时，管理员可在创建成功页或自己创建的智能体卡片点击「分配权限」，选择可使用的账号。接收者可从自己的智能体列表发起对话，运行使用自己的账号、会话和数据权限。取消勾选并保存后，该账号无法再运行此智能体。
- 管理员在「管理后台 → 组织与账号 → 用户管理」用邮箱和初始密码开通普通账号，并可按需绑定员工或配置部门、应用和角色。未绑定的本地账号可以登录，业务查询依照账号已获得的数据权限。用户从工作区侧栏进入独立的「账号」页。`auth.local.allow_registration` 控制本地自助注册。企业身份提供方通过 OIDC 接入，见[单点登录配置](backend/docs/SSO.md)。
- 单机部署可使用 SQLite。数据库的 `sqlite_dir` 相对网关工作目录解析，主库文件名为 `deerflow.db`。应用也支持配置 PostgreSQL。见[后端配置](backend/docs/CONFIGURATION.md)。

## 组织架构

系统管理员在「管理后台 → 系统组织管理 → 组织架构」按层展开部门树，在「公司管理」或「部门管理」执行新增、查询、查看、修改和删除。详情按来源字段字典展示公司 29 个字段和部门 28 个字段。字段较多时可在弹窗内滚动，底部操作按钮始终可见。批量维护可通过「批量导入组织」或 `POST /api/v1/admin/organization/import` 完成。

组织树接口 `GET /api/v1/admin/organization/units` 支持 `parent_id`、`offset` 和 `limit`。名录接口 `GET /api/v1/admin/organization/directory` 按 `kind` 选择公司或部门，支持搜索参数 `q` 和分页。部门名录也可按所属公司名称或编码搜索。

维护页面通过 `GET /api/v1/admin/organization/fields/{kind}` 获取字段定义，通过 `/api/v1/admin/organization/records/{kind}` 管理单条记录。既有记录的来源标识固定，上级调整会校验归属和循环关系。删除前会检查下级和其他引用。浏览器写入使用现有管理员会话及 CSRF 请求头。

「员工管理」使用独立的 `employees` 表。系统管理员可在 `/workspace/admin/employees` 按部门筛选、查询、查看、新增、修改或删除档案。工号是全局唯一的文本，姓名、公司 ID 和部门 ID 必填，岗位、手机号和邮箱选填。选中有效部门后自动带出所属法人。公司、部门使用系统内的组织节点 ID，名称和编码在查询时关联显示。首次建表不导入人员。

员工管理接口位于 `/api/v1/admin/organization` 下。`GET /employee-departments` 提供部门树和所属公司。`GET /employees` 支持 `q`、`company_id`、`department_id`、`offset` 和 `limit`。新增使用 `POST /employees`，详情和修改使用 `GET /employees/{id}`、`PUT /employees/{id}`。修改请求体和删除请求 `DELETE /employees/{id}?revision=…` 均须带上所读版本。档案的增删改不会创建账号、变更开户候选人或调整权限。

人力系统的人员信息与任职记录写入系统库的 `personnel_records` 表。表保留人员字典的 26 个来源字段，通过组织 ID 关联公司和部门。`psncode` 标识同一员工，配合生效日期查询多条任职变动记录。

账号的部门授权存入 `account_department_grants`，以账号 ID 和部门节点 ID 关联。`include_descendants` 为真时展开部门子树，为假时只授权该节点。选择绑定员工时，从人力系统的有效主职记录中查找。解除绑定后，该账号须重新登录。

使用人力查询时，管理员在「系统应用管理」绑定来源、成员和智能体，系统库可复用「能力中心」已保存的连接。系统按发起对话的账号核验公司权限。查询外部库时，缺失或重复的有效公司映射会中止本次查询。跨公司或集合存在同名、同码部门时，可在部门目录中确认后按 `department_unit_id` 定位。

数据库智能体关闭追问后，不会自动引用先前问题。用户仍可以主动引用消息。将聊天历史轮数设置为零会限制发送给模型的上下文，已保存的会话记录仍保留。

批量导入示例中有前导零的编码请使用字符串。浏览器会将原始 JSON 提交给网关，避免大整数在前端重新序列化时丢失精度。

```json
{
  "companies": [
    {"spg_org_num": "00001", "company": "GRP", "descr": "集团示例", "eff_status": "A"},
    {"spg_org_num": "00002", "company": "AAA", "descr": "甲公司", "spg_org_parent": "00001", "eff_status": "A"}
  ],
  "departments": [
    {"spg_org_num": "00002", "setid": "S01", "deptid": "001", "descr": "综合部", "eff_status": "A"},
    {"spg_org_num": "00002", "setid": "S01", "deptid": "002", "descr": "行政组", "parent_node_name": "001", "eff_status": "A"}
  ]
}
```

公司按五字码识别，部门按公司五字码、`setid` 和部门编码识别。编码用文本传递。导入批次须包含记录引用的所属公司和各级上级。上级字段留空时，公司成为根节点，部门挂在所属公司下。公司以 `A` 为有效，部门支持 `A` 和 `L`。导入仅新增或更新批次中的来源记录。

<a id="custom-sandbox-image"></a>

## 自定义沙箱镜像

需要定制沙箱依赖时，构建与当前沙箱提供方兼容的镜像，再在 `config.yaml` 中填写对应的镜像配置。先验证文件读写、命令执行和资源回收，再开放给业务账号使用。镜像及提供方参数见[沙箱配置](backend/docs/CONFIGURATION.md)。

## 项目目录

| 目录 | 用途 |
| --- | --- |
| [backend](backend/README.md) | 网关、智能体运行时、数据库、账号与权限 |
| [frontend](frontend/README.md) | 工作区、登录、设置和对话界面 |
| [examples](examples/README.md) | 工具、知识库、工作流及其他扩展示例 |
| [deploy/helm](deploy/helm/sinopharm/README.md) | Kubernetes 部署 |
| [backend/docs](backend/docs/README.md) | 认证、配置和后端技术文档 |

## 兼容升级说明

新代码使用 `sinopharm`、`sinopharm_extension_api` 和 `sinopharm` 命令。旧 Python 导入和 `deerflow` 命令保留兼容入口；插件发现组仍为 `deerflow.extensions`。旧分发包依赖与 Python 导入别名不同，升级第三方插件前应在隔离环境中核对依赖。

升级已有实例请保留原有 Compose 项目名、Helm 发布名、卷路径及数据库配置。若新旧数据目录同时存在，请显式设置 `SINOPHARM_HOME` 指向已有数据。备份目录可用 `SC_BACKUP_DIR` 指定；默认优先新目录，新目录不存在时回退到已有旧备份目录。切换前先做备份，回退时使用旧版本和原配置，不要清空卷。

#### 环境变量前缀迁移

升级前，将部署配置中使用的 `DEER_FLOW_` 前缀换成 `SINOPHARM_`，逐项保留原值。检查 Compose 的 dotenv 文件及启动环境、Helm values 和外部 Secret、CI/CD 变量、systemd 或其他进程管理器、配置文件内的变量引用以及对外维护的启动脚本。原有 `SC_`、`AUTH_JWT_SECRET`、`BETTER_AUTH_SECRET` 和 `PROVISIONER_API_KEY` 保持原样。

- Compose 部署保留一份仅限回退版本使用的原始环境配置。新版本使用同值的新变量，包括数据根目录、配置路径、Redis URL、内部认证令牌和凭据加密密钥。使用独立的环境配置启动新版本，发布校验会拒绝传入网关或其他组件的旧变量。
- Helm 自动生成的应用 Secret 会继承原值，并在其中保留两套键名，以支持滚动更新期间的旧 Pod 和回退。使用 `existingAppSecret` 时，在升级前用原值创建 `SINOPHARM_INTERNAL_AUTH_TOKEN` 和 `SINOPHARM_CREDENTIALS_KEY` 对应的新键。回退有效期内保留旧键。使用 `helm template` 离线生成的随机 Secret 不应用于已有环境。通过能访问当前 Secret 的 Helm 升级流程保留既有值。
- 放量前验证新实例连接原数据库、Redis 和卷，使用既有会话登录，读取已有的加密凭据，核对内部认证，以及多副本间的会话、流式事件和沙箱归属。以旧版本和对应环境配置演练回退。生产发布和回退演练均通过、外部注入与任务全部切换、旧 Pod 已退出且回退窗口结束后，为托管 Secret 设置 `retainLegacyAppSecretKeys: false`，并移除外部 Secret 中的旧键。逐个发布检查集群中的 Secret 键名，确认旧键已移除后再删除 Chart 的继承逻辑。

## 运维与数据交付

- 管理后台使用实际数据库探测反馈连接状态；关账缓存使用异步 Redis，本地缓存达到容量上限时淘汰最久未访问的条目。缓存降级不跳过交付前的权限复核。
- 工坊经营简报由服务端重新核验查询凭证和导出权限后生成。下载 HTML 后可在浏览器打印。
- 最新自动备份状态区分成功、失败和过期；通过 `SC_BACKUP_STATUS_PATH` 或 `SC_BACKUP_DIR` 配置状态来源，`SC_BACKUP_MAX_AGE_HOURS` 默认 36。备份清单验证不等于恢复验证，请定期在隔离 PostgreSQL 实例演练恢复。
- 飞书和企业微信告警只有业务响应确认后才记为发送成功；自定义 Webhook 仍按 HTTP 状态判断。

## 来源和许可

SinopharmClaw 从 DeerFlow v2.2.0 派生。项目保留上游版权和 MIT 许可证。[上游版本](https://github.com/bytedance/deer-flow/tree/v2.2.0) · [许可证](LICENSE)
