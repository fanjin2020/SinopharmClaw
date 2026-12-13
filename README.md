# SinopharmClaw

SinopharmClaw 是基于 DeerFlow v2.2.0 的企业智能体工作台。使用者可以与模型对话、创建自定义智能体、调用授权工具，并在同一工作台查看对话和生成的报告。

当前源码包含中文版工作区、自定义智能体、应用账号管理和产品组织架构。管理员可通过网关批量导入组织，分别设置智能体使用权与账号可查询的公司范围。

### 国药云智管理入口

- 在「管理后台 → 用户管理」新增或修改账号时选择管理权限。系统管理员维护全部账号和全局设置。分级管理员只能管理本人绑定公司及获准下级中的普通账号。业务数据权限仍按角色和公司单独校验。
- 「智能体管理」可维护管理范围内的名称、简介、工作指令。分配使用权限不会授予修改权。普通用户在工作台维护自己的智能体。
- 系统管理员在「管理后台 → 聊天上下文」设定历史轮数。留空为自动，填 0 关闭，1 至 500 表示保留最近若干轮。提问次数不限，单次提交仍受模型长度限制。新问题可以说“换个话题”。
- 「设置 → 运行限制」由系统管理员设定全局上限。分级管理员只能设定自身限制和默认模型。
- 「管理后台 → Token 管理」按日期、公司、员工、账号或模型检索用量。时间采用北京时间。历史记录只显示可追溯的信息。会话经代理或转发时，请求来源可能为代理地址。用量为模型上报的累计计数，结算前请和服务商账单核对。

### 随智能体共享技能

1. 在“能力中心 → 技能 → 我的技能”查看个人技能和已启用的内置技能。“官方内置”还会列出未启用的内置项。管理员可以在这里启用技能。
2. 在技能卡片选择“配置权限”，选中自己创建的智能体并绑定。也可以在智能体设置中按名称、标识或说明搜索，批量勾选后保存。数据库智能体还需开启数据查询和技能指引。
3. 管理员通过“分配智能体给账号”或智能体卡片上的“分配权限”维护整个智能体的使用名单。已分配的账号自动继承后续绑定，无需重新安装技能。
4. 在“智能体共享技能”中按来源打开对话，通过输入框的 @ 选择技能。共享只授予使用权，薪酬数据仍要求薪资角色，并按当前账号的组织授权过滤。取消绑定、停用或撤销分配后，下一轮按最新配置校验。

安装到个人技能库不会自动绑定智能体。普通智能体选择“使用全部已启用能力”时，使用者沿用自己的技能库。明确勾选的自定义技能以只读正文参与对话，不共享创建者的文件目录、脚本、密钥或数据权限。

## 中文产品文档

启动后从首页「文档」进入 `/zh/docs`。可直接阅读[中文文档首页](frontend/src/content/zh/index.mdx)、[架构与数据模型](frontend/src/content/zh/application/index.mdx)、[组织和账号授权](frontend/src/content/zh/application/quick-start.mdx)与[人力统计规则](frontend/src/content/zh/application/configuration.mdx)，也可下载[完整 Word 手册](frontend/public/handbook/SinopharmClaw-zh.docx)。英文技术资料仍可从 `/en/docs` 访问。

### 智能调度和人力报告

在智能体设置中绑定人力数据源后，可单独设置普通问答、数据查询、技能、历史引用和 PDF、Word、Excel 导出。默认按本轮问题调度，解释公式、改写及导出原回答无需重查人力库。管理员可在「能力中心 → 技能 → 自定义」导出备份并删除可编辑的技能。

[人力报告技能 V3](examples/hr-organization-personnel-report-v3/SKILL.md) 提供统计口径与图表说明。试问“请按我的授权范围生成一份涵盖 29 列的人力资源图表报告”。回答完成后，可在下方预览报告并下载已开放的格式。完整统计快照可生成含专题图表的 PDF、含 12 张可编辑图表的 Word，以及带图表和汇总数据工作表的 Excel。无快照时保留原文。参阅[统计与导出说明](frontend/src/content/zh/application/configuration.mdx)。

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
- 上传 Skill 时，系统先检查安装包，再提交完整内容供模型审核。部署时可在 `skill_evolution.moderation_model_overrides` 配置审核专用的模型参数。审核异常会显示在安装结果中。
- 在「设置 → 运行限制」调整单轮最长运行时间和最大步数，在「能力中心 → 技能 → Skill 上下文」调整单轮正文加载上限，在聊天页顶部的「聊天上下文」设置带入的历史轮数。设置按账号保存，从下一轮生效。
- `agents_api.enabled` 控制自定义智能体管理。启用后，打开「智能体 → 新建」，用对话确定用途、服务对象和输出。可点击「生成草稿」整理当前讨论，也可在对话中继续修改。点击「预览并创建」核对名称、简介和工作指令，再点击「确认创建」。已创建的智能体可在设置中调整模型和工具。
- 使用 `agent_storage.backend: db` 时，管理员可在创建成功页或自己创建的智能体卡片点击「分配权限」，选择可使用的账号。接收者可从自己的智能体列表发起对话，运行使用自己的账号、会话和数据权限。取消勾选并保存后，该账号无法再运行此智能体。
- 管理员在「管理后台 → 用户管理」用邮箱和初始密码开通普通账号，也可启用或停用已有账号。用户从工作区侧栏进入独立的「账号」页。`auth.local.allow_registration` 控制本地自助注册。企业身份提供方通过 OIDC 接入，见[单点登录配置](backend/docs/SSO.md)。
- 单机部署可使用 SQLite。数据库的 `sqlite_dir` 相对网关工作目录解析，主库文件名为 `deerflow.db`。应用也支持配置 PostgreSQL。见[后端配置](backend/docs/CONFIGURATION.md)。

## 组织架构

管理员在「管理后台 → 组织架构」按层展开公司和部门，在「公司管理」或「部门管理」执行新增、查询、查看、修改和删除。详情按来源字段字典展示公司 29 个字段和部门 28 个字段。字段较多时可在弹窗内滚动，底部操作按钮始终可见。批量维护可通过「批量导入组织」或 `POST /api/v1/admin/organization/import` 完成。

组织树接口 `GET /api/v1/admin/organization/units` 支持 `parent_id`、`offset` 和 `limit`。名录接口 `GET /api/v1/admin/organization/directory` 按 `kind` 选择公司或部门，支持搜索参数 `q` 和分页。部门名录也可按所属公司名称或编码搜索。

维护页面通过 `GET /api/v1/admin/organization/fields/{kind}` 获取字段定义，通过 `/api/v1/admin/organization/records/{kind}` 管理单条记录。既有记录的来源标识固定，上级调整会校验归属和循环关系。删除前会检查下级和其他引用。浏览器写入使用现有管理员会话及 CSRF 请求头。

人员信息与任职记录写入系统库的 `personnel_records` 表。表保留人员字典的 26 个来源字段，通过组织 ID 关联公司和部门。`psncode` 标识同一员工，配合生效日期查询多条任职变动记录。

账号的公司数据范围存入 `organization_user_grants`，以账号 ID 和公司组织 ID 关联。`include_descendants` 为真时包含本公司及下级公司，为假时限定本公司。每家公司的数据范围包含该公司直属部门的记录。

使用人力查询时，管理员先在「能力中心」保存连接，在智能体设置中绑定数据源，再为使用者分配智能体和公司范围。系统按发起对话的账号核验公司权限。查询外部库时，缺失或重复的有效公司映射会中止本次查询。跨公司或集合存在同名、同码部门时，可在部门目录中确认后按 `department_unit_id` 定位。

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
| [deploy/helm](deploy/helm/deer-flow/README.md) | Kubernetes 部署 |
| [backend/docs](backend/docs/README.md) | 认证、配置和后端技术文档 |

## 来源和许可

SinopharmClaw 从 DeerFlow v2.2.0 派生。项目保留上游版权和 MIT 许可证。[上游版本](https://github.com/bytedance/deer-flow/tree/v2.2.0) · [许可证](LICENSE)
