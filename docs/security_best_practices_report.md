# SinopharmClaw 代码审查与修改清单

审查日期为 2026 年 12 月 12 日，范围是本机 `main` 工作区，开始时的提交为 `d59eb8d`。审查开始前已有一批已修改和未跟踪文件。以下清单按审查前文件内容比对，保留原有工作。未连接生产数据库，未发布、重启服务器或推送仓库。

本次核对了 23 条 Codex 审查意见，另附按模块整理的修改及回归记录。可直接查看[基线结果与未验证项](backend_baseline_20261212.md)、[关键修改跳转](#关键修改跳转)和[文件变更清单](#文件变更清单)。

## 重点结论

优先核对了从账号登录、智能体分配、数据源绑定、公司授权、工具执行到统计答复的整条路径。修正集中在三个问题上。

1. 受限智能体单独装配时遗漏了执行阶段的若干检查。现在沿用现有授权、输入清理和运行限制，数据库工具仍由服务端提供，草稿对话没有工具。
2. 部分数据缺失可能产生看似完整的答案。现在逐家核对外部公司，查询错误会阻止使用先前成功的统计结果覆盖回答，入职和离职分开校验。
3. 管理操作存在部分写入、旧数据覆盖及跨账号回调风险。现在账号角色与启停共用事务，整批权限校验成功后才替换，组织详情重新读取，离开页面后丢弃旧回调。

保留原有 Next.js 页面、FastAPI 网关、LangGraph 运行时、应用层与运行库的依赖方向、数据库表和迁移链。此次没有新建服务，也没有新增数据库迁移。代码路径相对项目根目录，行号以本次修改后的文件为准。表中 H 表示 `backend/packages/harness/sinopharm`，G 表示 `backend/app/gateway`，W 表示 `frontend/src/components/workspace`。

## Codex 审查逐项处理

只读代码审查以本地上游起点 `58fc5bd` 为参照，同时核对本地新增文件。23 条意见按原优先级列出，编号用于定位，不代表 23 个独立安全漏洞。验证栏给出对应的测试或代码检查范围，运行结果单独列在后文。

### P1　影响权限、隐私或统计可信度

| 编号 | 问题与影响 | 本次处理及定位 | 验证重点 |
| --- | --- | --- | --- |
| 01 | 人力工具在装配时筛选，执行时缺少普通工具使用的授权检查 | `H/agents/lead_agent/agent.py` 的受限分支保留授权提供方，`H/agents/middlewares/tool_error_handling_middleware.py` 的 `_execution_guards` 复用执行校验和独立策略 | 确认授权检查位于执行前，工具列表仍只有人力查询 |
| 02 | 草稿与人力查询可能遗漏输入清理和配置好的个人信息脱敏 | 同文件 `build_restricted_runtime_middlewares` 接入清理与可选脱敏，删除输入清理器调试日志的正文预览 | 草稿无工具，启用脱敏时检查装配顺序。部署仍需配置脱敏开关及密钥 |
| 03 | 创建者维护的技能和工作指令进入系统提示，混淆了指令来源 | `H/tools/hr_database.py` 的 `_current_data_view` 将允许使用的业务资料放进临时用户消息。系统提示由框架和部署方控制 | 已分配账号仅读取勾选且授权的技能，原始消息保持不变 |
| 04 | 手动压缩可能把人力会话写入长期记忆 | `H/config/agents_config.py` 和 `H/runtime/context_compaction.py` 共用 `agent_memory_allowed` | 禁用记忆和绑定数据库两种情况均要求跳过写入 |
| 05 | 授权公司在外部库中缺失时，部分人数可能被误认为全部人数 | `G/data_sources/query.py` 的 `_check_company_mapping` 逐个验证有效公司编码。映射、分页和汇总使用同一 PostgreSQL 只读快照 | 模拟完整、重复、停用及缺失映射，另查事务设置。仍需真实外部视图验收 |
| 06 | 最后一次查询出错或已转为明细时，先前的汇总可能改写最终回答 | `H/tools/hr_database.py` 的 `_current_statistics` 核对本轮工具消息、错误状态和统计口径 | 成功后再失败时保留错误提示 |
| 07 | 入职与离职数字对调仍能通过原先的数字集合检查 | 同文件 `_verify_statistics` 逐个绑定指标名称和人数。不能可靠确认时展示数据库表格 | 入职 10、离职 3 被对调时恢复正确值。此检查仅覆盖返回的汇总指标 |
| 08 | 浏览器重组 JSON 可能改变超出安全整数范围的来源编号 | `W/administration/organization-import-dialog.tsx` 和 `frontend/src/core/organization/api.ts` 保留原始 JSON，服务端继续校验 | 大整数原文提交，建议带前导零的编码始终传字符串 |

### P2　影响一致性、稳定性和可维护性

| 编号 | 问题 | 修改位置与结果 | 验证重点 |
| --- | --- | --- | --- |
| 09 | 增量更新公司时省略三字码，部门校验缺少参照 | `G/organization/importing.py`、`H/persistence/organization/catalog.py` 在同一事务读取需保留的公司三字码 | 与库中保留值冲突则整批拒绝 |
| 10 | 不同公司或集合内的同码部门容易混淆 | `G/data_sources/query.py` 和 `H/tools/hr_database.py` 在授权目录返回并接受 `department_unit_id` | 仅传歧义编码时提示确认，唯一标识仍与公司权限取交集 |
| 11 | 账号历史偏好可能重新带入创建者已关闭的追问 | `H/tools/hr_database.py` 先判断智能体开关，再应用账号历史轮数 | 自动历史关闭时仍允许本轮主动引用 |
| 12 | 零轮历史时旧摘要仍可能由状态注入 | `H/agents/middlewares/chat_history_window_middleware.py` 创建当次视图，排除历史摘要及跨轮记录 | 检查原始检查点、系统消息和当前目标未改写 |
| 13 | 人力智能体过滤历史时丢失当前目标的续执行消息 | `H/tools/hr_database.py` 仅保留本轮工具交互和框架标识的目标续执行提示 | 续执行和无关隐藏历史分别检查 |
| 14 | 受限分支遗漏重复调用及令牌限制 | `H/agents/lead_agent/agent.py` 提取共用的 `_run_limit_middlewares` | 启用对应配置时检查两类中间件 |
| 15 | 部署方统一提示扩展在受限分支未生效 | `H/agents/lead_agent/prompt.py` 的 `apply_lead_prompt_overlay` 用于两条装配路径 | 检查前置指令和草稿默认提示 |
| 16 | 打开设置后后台刷新，保存其他内容可能覆盖数据源 | `W/agents/agent-settings-dialog.tsx` 比较打开时的初始选择 | 仅改名不提交后台刚更新的数据源 |
| 17 | 重新绑定数据源后追问选项可能与界面不一致 | 同文件首次绑定时显式提交当前追问值 | 从无绑定切换到系统人力库后核对请求 |
| 18 | 组织详情表单可能继续使用旧缓存 | `W/administration/organization-record-dialog.tsx` 每次打开重新获取，等新记录返回再初始化表单 | 查看后模拟一次同步，再打开编辑核对名称 |
| 19 | 加载系统 TLS 证书时可能阻塞异步请求 | `G/data_sources/database.py` 在工作线程准备证书，连接在异常时也释放 | 模拟连接验证线程、事务与异常释放 |
| 20 | 旧迁移测试固定断言过期的头版本 | `backend/tests/test_migration_0047_mcp_oauth_tokens.py` 验证历史迁移仍在链内且只有一个头，组织测试继续核对现有最新迁移 | 保留现有迁移文件及数据库结构 |
| 21 | 人力智能体实际模型覆盖参数没有写入装配记录 | `H/agents/lead_agent/agent.py` 向模型和装配记录传递相同的覆盖参数 | 核对两处参数传递及模型选择测试 |

### P3　影响管理页面表现

| 编号 | 问题 | 修改位置与结果 | 验证重点 |
| --- | --- | --- | --- |
| 22 | 保存智能体后可分配权限标志可能丢失 | `G/routers/agents.py` 的更新响应按当前管理员和授权存储重新计算 `can_assign` | 创建、详情和更新结果一致，接收者不可再分配 |
| 23 | 退出创建页后旧请求可能继续查询或显示提示 | `frontend/src/app/workspace/agents/new/page.tsx` 按账号隔离草稿，卸载后忽略旧请求和补查结果 | 保存中离开页面再返回失败，确认不再补查 |

## 清单扩展检查与修改

| 编号 | 处理内容 | 定位及验收方法 |
| --- | --- | --- |
| A1 | 角色和账号启停改为同一事务。检查最后一名在用管理员时只判断是否还有另一名，拒绝冲突时不留下局部变更 | `G/auth/repositories/sqlite.py`、`G/routers/admin_users.py`。检查降级、停用、组合更新和重复提交 |
| A2 | 公司授权每 500 家一批，先确认全部公司存在再替换。SQLite 先取得写事务，PostgreSQL 锁定账号和相关公司。前端加载失败时禁止保存空列表 | `G/data_sources/grants.py`、`W/capabilities/company-permissions-dialog.tsx`。用 1,001 家公司验证跨批校验与末批失败回滚 |
| A3 | 统一凭据校验错误处理，避免把密码、模型密钥或原始请求体返回给调用者。管理写入记录操作者、路由模板、有限长度的目标、结果及请求标识 | `G/sensitive_input.py`、`G/trace_middleware.py`。检查错误响应与日志不含测试口令、查询字符串或请求正文。日志沿用现有日志系统，未新建不可篡改存储 |
| A4 | 只允许已保存且已绑定的数据源。拒绝统计请求中会被忽略的检索条件。非空短页直接推算总数，计数子查询移除排序，越界空页仍查真实总量 | `G/data_sources/query.py`、`H/tools/hr_database.py`。检查授权撤销、人员 29 字段、快照、统计口径和分页 |
| A5 | 工作区折叠标志改为 SC。内部临时协议标志、浏览器元素引用、钉钉暂存字段、临时搜索名及相应测试同步更名。OIDC 新状态用 `sc_oidc_state_`，仍可在原有效期内完成旧登录回调 | `W/workspace-header.tsx`、`G/auth/oidc_state.py`、`H/sandbox`、`H/community` 和相关测试。保留上游版权、包导入名、数据库路径、既有外部记忆标识与数据分析变量，避免历史记录失联 |
| A6 | 清理 9 处异常重复的机翻注释，核对清理前后 Python 语法树相同。整理 Python 及两个聊天页面的导入顺序 | 涉及消息总线、渠道、GitHub 事件、读写中间件及测试。全库检查与本次改动检查分开计数 |

### 后端全量测试期间的补充修改

| 编号 | 问题与影响 | 处理方式 |
| --- | --- | --- |
| B1 | 创建智能体时，父目录不可用也可能被报告为智能体已存在 | [文件存储](../backend/packages/harness/sinopharm/persistence/agents/file.py#L128)单独准备父目录，仅对目标目录执行排他创建和冲突处理。错误日志测试检查异常对象及实际文件名，兼容 Windows 路径显示 |
| B2 | 渠道接收附件时，构造 HTTP 客户端会同步加载证书，内联附件也产生等待 | [附件接收](../backend/app/channels/manager.py#L1481)仅在首次需要下载时在线程中创建客户端，同一条消息内复用，离开作用域时关闭。保留重名文件排他创建和脱敏日志 |
| B3 | 旧品牌提示和实际返回内容不一致 | 统一 [MCP 客户端](../backend/packages/harness/sinopharm/client.py#L1519)、[任务运行时](../backend/packages/harness/sinopharm/mcp/tasks/runtime.py#L93)和[依赖提示](../backend/packages/harness/sinopharm/reflection/resolvers.py#L22)的产品名，更新网关、任务及 ACP 断言。保留公开类名和协议头 |
| B4 | 部署说明遗漏多副本约束、密钥和索引配置，示例测试依赖旧英文注释 | 补回 [Helm 配置说明](../deploy/helm/sinopharm/README.md)，核对模板渲染。Gemini 示例和开发启动脚本按模型标识与命令识别，保留行为断言 |
| B5 | Windows 异步循环初始化被测试网络限制误拦截，测试进程还可能污染后续 Git 配置 | 在事件循环就绪后再启用测试网络限制。Git 测试按现有配置条数追加临时钩子配置，结束后撤销。钉钉本机回环测试使用局部代理例外 |
| B6 | 测试样本准备在 Windows 发生路径长度和时间戳兼容问题 | [长文件名测试](../backend/tests/test_local_sandbox_atomic_writes.py#L291)使用 Windows 扩展路径保留 243 字符文件名。渠道测试只对实际符号链接指定不跟随链接选项。未改系统注册表、全局代理或 Git 配置 |
| B7 | 多实例刷新同一 MCP 令牌时，客户端准备证书可能阻塞续租，第二个实例重复使用旧令牌并被拒绝 | [刷新流程](../backend/packages/harness/sinopharm/mcp/oauth.py#L442)在线程中构造客户端，保留原有租期、请求超时和校验。新增线程断言，使用本机模拟端点复核两个实例跨三个租期仅发出一次刷新请求 |
| B8 | 记忆文档在 Windows 上用反斜杠与文档里的正斜杠比较，造成误报 | 统一文档测试的路径表示，继续从运行时解析用户与智能体目录，并保留旧路径禁用检查 |
| B9 | 记忆淘汰测试的近期确认日期固定在 8 月，到了 12 月已不再符合近期样本的假设 | [记忆更新测试](../backend/tests/test_memory_updater.py#L266)使用相对日期，分别设置为距执行日 1 天和 588 天，保留原来的新旧排序断言。生产衰减策略不变 |
| B10 | Windows 自动换行使沙箱读回值与样本字符串不同，16 组同步和异步测试失败。pnpm 测试的临时搜索路径也遗漏系统工具 | 明确按原文写入样本，保留逐字比较。Windows 下只向原有测试路径追加系统工具目录，继续隔离真实包管理器 |
| B11 | 在 Windows 生成 Linux 节点的挂载配置时，部分目录被拼成反斜杠路径 | [部署路径处理](../docker/provisioner/app.py#L155)以配置的目标根目录决定路径规则。路径拼接、根目录范围校验和 PVC 相对路径使用同一套规则，补充 Linux、Windows 盘符和共享目录三类测试 |
| B12 | 支持包和启动器测试各自截取脚本，中文注释变动后 36 项断言无法运行。网关慢启动测试还会在计时过程中反复派生系统命令 | 从命令边界提取同一段脚本，只传递样本所需的环境变量。等待测试用内存时钟推进真实轮询，仍验证超时、启动成功、清理次数和错误提示。配置版本脚本测试复用仓库的 Git Bash 查找方式 |
| B13 | 两个已提交的技能创建脚本在翻译注释后，现有 CI 例外登记的文件摘要过期 | 逐个比对 `58fc5bd` 中已预审的原文件。两份脚本的 Python 语法树、固定命令、参数列表、调用位置及标准流处理均一致。只刷新[原两条记录](../.github/skill-review-waivers.v1.json)的主摘要，未增加例外或延长期限。可信基线的校验规则和运行时扫描均保留，当前工作区修改无法自行批准远端检查 |
| B14 | 部分 Python 版本对用户信息中含方括号的 URL 解析结果不一致，技能历史回滚测试的样本也存在 Windows 换行差异 | [技能扫描](../backend/packages/harness/sinopharm/skills/skillscan/orchestrator.py#L1445)统一拒绝将这类格式识别为可信本机地址，正常 IPv6 地址仍可识别。回滚测试按原文写入，保留并发顺序和历史内容断言 |
| B15 | 上传最长文件名受 Windows 临时目录长度影响，异常路径断言依赖字符串转义方式 | 沙箱和上传共用测试路径适配函数，保留 255 字节同名去重、批内文件内容和错误响应检查。日志检查改为比较完整异常文本 |
| B16 | 网页提取器降级后，无基准地址时可能丢失相对链接或重复标题 | [正文回退](../backend/packages/harness/sinopharm/utils/readability.py#L229)同时覆盖有无基准地址的情形。核对相对链接、图片、文档基准地址和不完整标记，不替换正常提取的无链接正文 |
| B17 | 阻塞检查中的默认下载样本没有地址，延迟创建客户端后跳过了读取过程 | 以渠道是否注册专用读取器区分两条路径。模拟默认下载时提供保留域名地址，读取器由测试替身接管。断言实际落盘字节并重跑完整阻塞组 |
| B18 | 插件能力初始化失败时可能留下部分已准备的绑定，关闭后仍能读到旧绑定 | [能力装配](../backend/packages/harness/sinopharm/extensions/host_capabilities.py#L66)先在局部保存待发布内容，成功后统一发布，关闭时清空。Windows 实测不支持的自动发布启动会明确失败，绑定为空且技能原文不变。Ubuntu 实测正常发布、撤销与重启 |
| B19 | 依赖 POSIX 目录描述符的技能测试在 Windows 上将不稳定摘要误判为版本冲突 | [资产版本测试](../backend/tests/test_skill_asset_versions.py#L18)将五个稳定摘要用例限定在具备相应原语的平台，并在 Windows 单独验证不支持的摘要不能复用。原五项和端到端发布均已在 Ubuntu 执行，未降低生产发布要求 |

### 关键修改跳转

- **授权与账户**　[账户一次更新](../backend/app/gateway/auth/repositories/sqlite.py#L311) · [分批授权](../backend/app/gateway/data_sources/grants.py#L52) · [授权保存保护](../frontend/src/components/workspace/capabilities/company-permissions-dialog.tsx#L120) · [智能体更新响应](../backend/app/gateway/routers/agents.py#L766)
- **查询与结果**　[查询入口](../backend/app/gateway/data_sources/query.py#L357) · [外部映射](../backend/app/gateway/data_sources/query.py#L392) · [外部只读连接](../backend/app/gateway/data_sources/database.py#L197) · [统计取值](../backend/packages/harness/sinopharm/tools/hr_database.py#L176) · [汇总核对](../backend/packages/harness/sinopharm/tools/hr_database.py#L238)
- **模型与工具**　[受限装配](../backend/packages/harness/sinopharm/agents/lead_agent/agent.py#L1199) · [执行校验](../backend/packages/harness/sinopharm/agents/middlewares/tool_error_handling_middleware.py#L347) · [本轮上下文](../backend/packages/harness/sinopharm/tools/hr_database.py#L267) · [记忆开关](../backend/packages/harness/sinopharm/config/agents_config.py#L35) · [历史窗口](../backend/packages/harness/sinopharm/agents/middlewares/chat_history_window_middleware.py#L17)
- **输入与管理**　[请求校验](../backend/app/gateway/sensitive_input.py#L8) · [管理写入日志](../backend/app/gateway/trace_middleware.py#L15) · [组织增量校验](../backend/app/gateway/organization/importing.py#L108) · [导入原文](../frontend/src/components/workspace/administration/organization-import-dialog.tsx#L47) · [绑定差异](../frontend/src/components/workspace/agents/agent-settings-dialog.tsx#L258) · [切换账号](../frontend/src/app/workspace/agents/new/page.tsx#L47) · [工作区缩写](../frontend/src/components/workspace/workspace-header.tsx#L41)

## 检查范围与证据

- 以审查前文件清单为基准。静态分类覆盖 2,565 个 Python、649 个 TypeScript 和 432 个 TSX 文件，另查脚本、配置和锁文件。Python 路由装饰器统计为 242 处，动态注册的接口另行检查。一份代码生成模板含占位符，未按可执行 Python 文件统计语法错误。
- 核查鉴权、输入、SQL 构造、文件与上传、外部请求、命令调用、网页渲染、日志、长函数和异常处理。额外的 Ruff 安全规则产生 219 条候选，含断言、进程调用、异常处理等。候选数不能直接当作缺陷数。重点人工复核近期改动和敏感调用路径，未逐行证明所有历史模块无缺陷。
- 本地浅克隆可见 4 个提交。凭据筛查遍历 6,884 个不同文件内容对象，按路径和位置汇总 1,076 条候选，含 976 条关键词、86 条基本认证模式、11 条私钥模式和 3 条云访问标识。后两类位置均在测试文件。未将匹配值写入报告。超大文件、超长行、二进制、未获取的历史及部署环境不在此结论内。关键词候选仍需按实际部署逐项确认。
- 离线验证覆盖应用逻辑和模拟连接。未向生产系统发起测试请求，未执行真实邮箱、单点登录提供方、模型付费请求或外部数据库写入。

### 用户清单覆盖情况

| 清单主题 | 已做检查 | 验证边界 |
| --- | --- | --- |
| 输入、查询与业务状态 | 核对人力查询字段白名单、条件绑定、公司与部门过滤、主职快照、批次回滚、重复提交和错误处理。抽核静态工具标记的 SQL，其中任务历史使用参数占位符，历史迁移使用固定表名或索引名 | 未在生产规模数据上做执行计划和负载对比。未把减少计数查询折算成未经测量的加速比例 |
| 登录、会话与管理权限 | 核对本地登录、OIDC 状态、管理员变更、智能体分配与撤销、公司范围、错误响应及审计日志 | 真实身份提供方、代理转发、浏览器跨域、日志平台保留期和二次认证仍由部署环境验收 |
| 模型、技能与前端 | 核对技能正文来源、工具授权、会话历史、草稿回调、组织导入、详情与权限弹窗。技能元数据的自定义解析器继承 `yaml.SafeLoader`，限制嵌套并拒绝别名 | 未使用真实模型评价报告文案。汇总核对不能代替整份报告的业务复核。Skill 上下文加载上限与技能文件写入配额是不同配置 |
| 文件、网络和外部能力 | 纳入上传、下载、重名写入、渠道、渲染、路径、XML、命令调用和外部请求等代码检索及仓库离线用例 | 没有对线上系统进行主动测试。实际出站策略、生产网络隔离、容器权限和独立沙箱提供方仍需部署验收 |
| 架构、开源与专项 | 保留网关和运行库分层、上游许可证与来源说明。核对依赖锁、兼容补丁、测试和版本记录 | 未进行独立法律合规认证。项目本次变更不含支付清算，未套用金融金额测试。未执行跨服务故障注入 |

## 依赖处理及待办

1. 前端初始审计记录 113 条告警，按审计工具分类为严重 1、高 39、中 60、低 13。移除未发现业务引用的 `nuxt-og-image`，更新 Next.js、KaTeX 和受影响的传递依赖。修订后冻结安装成功，复扫 1,056 个依赖项时工具报告 0 条已知告警。此数字仅反映本次锁文件和审计源。参考 [cross-spawn 公告](https://github.com/advisories/GHSA-ghv9-86vm-4v8m) 和 [Zod 公告](https://github.com/advisories/GHSA-mrhx-c7xc-m3w5)。
2. 文档主题 Nextra 4.6.1 在调用布局校验前已经取出 `children`。只将该校验项设为可选，补丁位于 `frontend/patches/nextra-theme-docs@4.6.1.patch`。已验证正常布局通过、未知属性被拒绝。升级主题时重新核对是否可以移除此补丁和定向覆盖。
3. 后端原锁文件审计了 248 个 PyPI 版本条目，报告 14 个包共 23 条告警，另有旧版 BoxLite 未取到审计数据。更新方案复扫 254 个版本条目，余下 3 条均来自间接依赖 `orjson 3.11.8`。本次审计数据未提供可用修复版本，列为发布前持续跟踪项。分别见 [PYSEC-2026-4403](https://osv.dev/vulnerability/PYSEC-2026-4403)、[PYSEC-2026-4405](https://osv.dev/vulnerability/PYSEC-2026-4405) 和 [PYSEC-2026-4406](https://osv.dev/vulnerability/PYSEC-2026-4406)。静态检索未发现应用代码直接导入，仍需考虑间接调用。

## 验证结果与使用边界

| 范围 | 实测结果 | 说明 |
| --- | --- | --- |
| 后端常规离线组 | 首轮 37,176 项通过，209 项失败，21 项错误，2,031 项跳过，另排除 14 项真实调用 | 230 项未通过的用例均有后续通过记录，含 6 项在 Ubuntu 复核的 POSIX 功能。600 项初次跳过的用例另有通过记录，1,431 项仍未验证 |
| 后端阻塞 I/O 组 | 首轮 336 项通过，1 项失败，8 项跳过。两次整组复测均为 337 项通过，8 项跳过 | 用实际写入内容核对附件。8 项跳过仍单列 |
| 后端重点回归 | 账号、审计、组织、人力数据和相关中间件 623 项通过，5 项跳过 | 这 5 项均在 Ubuntu 另行执行通过。先前较大范围的更新依赖回归共 928 项，首轮 912 项通过、2 项跳过、14 项未通过。14 项隔离复测均通过，未增加原定时限 |
| 前端 | 13 个测试文件、67 项用例全部通过。类型检查、ESLint 和本次改动格式检查通过 | 在本次锁文件的隔离安装目录内验证。未跑前端全部测试或生产浏览器端到端验收 |
| 工具与配置 | 后端 Ruff 静态检查通过，100 个本次改动的后端 Python 文件格式通过。Git 差异空白检查通过。uv 锁文件一致性、Helm lint 和 100 项 Helm 检查通过 | 后端全目录仍有 62 个本次未修改的文件不符合 Ruff 格式要求。部署脚本的 Python 文件通过静态检查，整文件仍有原有排版差异 |

首轮常规测试与代码修改部分重叠，随后按 JUnit 用例标识复核。没有把多次复测合并宣称为最终版本的整套零失败运行。详见[后端基线测试记录](backend_baseline_20261212.md)，包括 45 个常规组文件的失败数量和定位、跳过分类及复测环境。

本次针对项目使用的 DF 缩写进行替换。复查 Python、TypeScript、TSX、JavaScript 和 Shell 文件，独立大写缩写及本次迁移的旧内部标志均无命中。保留旧登录状态的限时读取、既有外部记忆键、上游许可与来源说明、包名、环境变量、协议头和存储路径。不要对小写数据分析变量、第三方标识或旧存储键作全局替换。

## 文件变更清单

以审查开始时 4,463 个工作区文件的 SHA-256 为基准，包含 Git 跟踪文件和未忽略的新文件。共 138 个路径发生变化，其中新增 4 个文件、修改 134 个文件、删除 0 个。此处按本次操作前的文件内容统计，不能用已有未提交代码相对于 Git 头提交的差异代替。

后端应用与运行库 43 项、前端页面和接口 9 项、回归测试与辅助代码 62 项、依赖、部署及构建 11 项、说明与记录 13 项。

<details>
<summary>后端应用与运行库（43）</summary>

- [`backend/app/channels/buzz.py`](../backend/app/channels/buzz.py)
- [`backend/app/channels/dingtalk.py`](../backend/app/channels/dingtalk.py)
- [`backend/app/channels/manager.py`](../backend/app/channels/manager.py)
- [`backend/app/channels/message_bus.py`](../backend/app/channels/message_bus.py)
- [`backend/app/gateway/auth/oidc_state.py`](../backend/app/gateway/auth/oidc_state.py)
- [`backend/app/gateway/auth/repositories/base.py`](../backend/app/gateway/auth/repositories/base.py)
- [`backend/app/gateway/auth/repositories/sqlite.py`](../backend/app/gateway/auth/repositories/sqlite.py)
- [`backend/app/gateway/data_sources/database.py`](../backend/app/gateway/data_sources/database.py)
- [`backend/app/gateway/data_sources/grants.py`](../backend/app/gateway/data_sources/grants.py)
- [`backend/app/gateway/data_sources/query.py`](../backend/app/gateway/data_sources/query.py)
- [`backend/app/gateway/github/dispatcher.py`](../backend/app/gateway/github/dispatcher.py)
- [`backend/app/gateway/organization/importing.py`](../backend/app/gateway/organization/importing.py)
- [`backend/app/gateway/routers/admin_users.py`](../backend/app/gateway/routers/admin_users.py)
- [`backend/app/gateway/routers/agents.py`](../backend/app/gateway/routers/agents.py)
- [`backend/app/gateway/routers/auth.py`](../backend/app/gateway/routers/auth.py)
- [`backend/app/gateway/routers/database_sources.py`](../backend/app/gateway/routers/database_sources.py)
- [`backend/app/gateway/routers/managed_models.py`](../backend/app/gateway/routers/managed_models.py)
- [`backend/app/gateway/routers/organization.py`](../backend/app/gateway/routers/organization.py)
- [`backend/app/gateway/sensitive_input.py`](../backend/app/gateway/sensitive_input.py)　新增
- [`backend/app/gateway/trace_middleware.py`](../backend/app/gateway/trace_middleware.py)
- [`backend/packages/harness/sinopharm/agents/lead_agent/agent.py`](../backend/packages/harness/sinopharm/agents/lead_agent/agent.py)
- [`backend/packages/harness/sinopharm/agents/lead_agent/prompt.py`](../backend/packages/harness/sinopharm/agents/lead_agent/prompt.py)
- [`backend/packages/harness/sinopharm/agents/middlewares/chat_history_window_middleware.py`](../backend/packages/harness/sinopharm/agents/middlewares/chat_history_window_middleware.py)
- [`backend/packages/harness/sinopharm/agents/middlewares/input_sanitization_middleware.py`](../backend/packages/harness/sinopharm/agents/middlewares/input_sanitization_middleware.py)
- [`backend/packages/harness/sinopharm/agents/middlewares/read_before_write_middleware.py`](../backend/packages/harness/sinopharm/agents/middlewares/read_before_write_middleware.py)
- [`backend/packages/harness/sinopharm/agents/middlewares/tool_error_handling_middleware.py`](../backend/packages/harness/sinopharm/agents/middlewares/tool_error_handling_middleware.py)
- [`backend/packages/harness/sinopharm/client.py`](../backend/packages/harness/sinopharm/client.py)
- [`backend/packages/harness/sinopharm/community/boxlite/box.py`](../backend/packages/harness/sinopharm/community/boxlite/box.py)
- [`backend/packages/harness/sinopharm/community/browser_automation/session.py`](../backend/packages/harness/sinopharm/community/browser_automation/session.py)
- [`backend/packages/harness/sinopharm/community/opensandbox/provider.py`](../backend/packages/harness/sinopharm/community/opensandbox/provider.py)
- [`backend/packages/harness/sinopharm/config/agents_config.py`](../backend/packages/harness/sinopharm/config/agents_config.py)
- [`backend/packages/harness/sinopharm/extensions/host_capabilities.py`](../backend/packages/harness/sinopharm/extensions/host_capabilities.py)
- [`backend/packages/harness/sinopharm/mcp/oauth.py`](../backend/packages/harness/sinopharm/mcp/oauth.py)
- [`backend/packages/harness/sinopharm/mcp/tasks/runtime.py`](../backend/packages/harness/sinopharm/mcp/tasks/runtime.py)
- [`backend/packages/harness/sinopharm/persistence/agents/file.py`](../backend/packages/harness/sinopharm/persistence/agents/file.py)
- [`backend/packages/harness/sinopharm/persistence/organization/catalog.py`](../backend/packages/harness/sinopharm/persistence/organization/catalog.py)
- [`backend/packages/harness/sinopharm/reflection/resolvers.py`](../backend/packages/harness/sinopharm/reflection/resolvers.py)
- [`backend/packages/harness/sinopharm/runtime/context_compaction.py`](../backend/packages/harness/sinopharm/runtime/context_compaction.py)
- [`backend/packages/harness/sinopharm/sandbox/remote_list_dir.py`](../backend/packages/harness/sinopharm/sandbox/remote_list_dir.py)
- [`backend/packages/harness/sinopharm/sandbox/remote_search.py`](../backend/packages/harness/sinopharm/sandbox/remote_search.py)
- [`backend/packages/harness/sinopharm/skills/skillscan/orchestrator.py`](../backend/packages/harness/sinopharm/skills/skillscan/orchestrator.py)
- [`backend/packages/harness/sinopharm/tools/hr_database.py`](../backend/packages/harness/sinopharm/tools/hr_database.py)
- [`backend/packages/harness/sinopharm/utils/readability.py`](../backend/packages/harness/sinopharm/utils/readability.py)

</details>

<details>
<summary>前端页面和接口（9）</summary>

- [`frontend/src/app/workspace/agents/[agent_name]/chats/[thread_id]/page.tsx`](../frontend/src/app/workspace/agents/%5Bagent_name%5D/chats/%5Bthread_id%5D/page.tsx)
- [`frontend/src/app/workspace/agents/new/page.tsx`](../frontend/src/app/workspace/agents/new/page.tsx)
- [`frontend/src/components/workspace/administration/organization-import-dialog.tsx`](../frontend/src/components/workspace/administration/organization-import-dialog.tsx)
- [`frontend/src/components/workspace/administration/organization-record-dialog.tsx`](../frontend/src/components/workspace/administration/organization-record-dialog.tsx)
- [`frontend/src/components/workspace/agents/agent-settings-dialog.tsx`](../frontend/src/components/workspace/agents/agent-settings-dialog.tsx)
- [`frontend/src/components/workspace/capabilities/company-permissions-dialog.tsx`](../frontend/src/components/workspace/capabilities/company-permissions-dialog.tsx)
- [`frontend/src/components/workspace/chats/chat-page.tsx`](../frontend/src/components/workspace/chats/chat-page.tsx)
- [`frontend/src/components/workspace/workspace-header.tsx`](../frontend/src/components/workspace/workspace-header.tsx)
- [`frontend/src/core/organization/api.ts`](../frontend/src/core/organization/api.ts)

</details>

<details>
<summary>回归测试与辅助代码（62）</summary>

- [`backend/tests/_host_path_helpers.py`](../backend/tests/_host_path_helpers.py)
- [`backend/tests/blocking_io/test_channels_ingest.py`](../backend/tests/blocking_io/test_channels_ingest.py)
- [`backend/tests/support/shell.py`](../backend/tests/support/shell.py)
- [`backend/tests/test_admin_users_router.py`](../backend/tests/test_admin_users_router.py)
- [`backend/tests/test_agent_account_grants.py`](../backend/tests/test_agent_account_grants.py)
- [`backend/tests/test_aio_sandbox.py`](../backend/tests/test_aio_sandbox.py)
- [`backend/tests/test_aio_sandbox_recovery_errors.py`](../backend/tests/test_aio_sandbox_recovery_errors.py)
- [`backend/tests/test_auth.py`](../backend/tests/test_auth.py)
- [`backend/tests/test_bench_opensandbox.py`](../backend/tests/test_bench_opensandbox.py)
- [`backend/tests/test_boxlite_provider.py`](../backend/tests/test_boxlite_provider.py)
- [`backend/tests/test_browser_automation.py`](../backend/tests/test_browser_automation.py)
- [`backend/tests/test_channel_credential_staging.py`](../backend/tests/test_channel_credential_staging.py)
- [`backend/tests/test_channel_file_attachments.py`](../backend/tests/test_channel_file_attachments.py)
- [`backend/tests/test_chat_history_window.py`](../backend/tests/test_chat_history_window.py)
- [`backend/tests/test_context_compaction.py`](../backend/tests/test_context_compaction.py)
- [`backend/tests/test_custom_agent.py`](../backend/tests/test_custom_agent.py)
- [`backend/tests/test_dev_entrypoint.py`](../backend/tests/test_dev_entrypoint.py)
- [`backend/tests/test_dingtalk_channel.py`](../backend/tests/test_dingtalk_channel.py)
- [`backend/tests/test_e2b_sandbox_provider.py`](../backend/tests/test_e2b_sandbox_provider.py)
- [`backend/tests/test_extension_manager.py`](../backend/tests/test_extension_manager.py)
- [`backend/tests/test_gemini_config_example.py`](../backend/tests/test_gemini_config_example.py)
- [`backend/tests/test_goal_operation_progress_worker.py`](../backend/tests/test_goal_operation_progress_worker.py)
- [`backend/tests/test_hr_database_sources.py`](../backend/tests/test_hr_database_sources.py)
- [`backend/tests/test_input_sanitization_middleware.py`](../backend/tests/test_input_sanitization_middleware.py)
- [`backend/tests/test_invoke_acp_agent_tool.py`](../backend/tests/test_invoke_acp_agent_tool.py)
- [`backend/tests/test_lead_agent_model_resolution.py`](../backend/tests/test_lead_agent_model_resolution.py)
- [`backend/tests/test_local_sandbox_atomic_writes.py`](../backend/tests/test_local_sandbox_atomic_writes.py)
- [`backend/tests/test_mcp_cache_reconciliation.py`](../backend/tests/test_mcp_cache_reconciliation.py)
- [`backend/tests/test_mcp_oauth_token_store.py`](../backend/tests/test_mcp_oauth_token_store.py)
- [`backend/tests/test_mcp_task_oauth.py`](../backend/tests/test_mcp_task_oauth.py)
- [`backend/tests/test_memory_documentation.py`](../backend/tests/test_memory_documentation.py)
- [`backend/tests/test_memory_updater.py`](../backend/tests/test_memory_updater.py)
- [`backend/tests/test_migration_0047_mcp_oauth_tokens.py`](../backend/tests/test_migration_0047_mcp_oauth_tokens.py)
- [`backend/tests/test_oidc_auth.py`](../backend/tests/test_oidc_auth.py)
- [`backend/tests/test_opensandbox_provider.py`](../backend/tests/test_opensandbox_provider.py)
- [`backend/tests/test_organization.py`](../backend/tests/test_organization.py)
- [`backend/tests/test_plugin_targets.py`](../backend/tests/test_plugin_targets.py)
- [`backend/tests/test_pnpm_script.py`](../backend/tests/test_pnpm_script.py)
- [`backend/tests/test_project_document_tools.py`](../backend/tests/test_project_document_tools.py)
- [`backend/tests/test_provisioner_pvc_volumes.py`](../backend/tests/test_provisioner_pvc_volumes.py)
- [`backend/tests/test_read_file_json_result_meta.py`](../backend/tests/test_read_file_json_result_meta.py)
- [`backend/tests/test_remote_list_dir.py`](../backend/tests/test_remote_list_dir.py)
- [`backend/tests/test_remote_search.py`](../backend/tests/test_remote_search.py)
- [`backend/tests/test_remote_search_record_framing.py`](../backend/tests/test_remote_search_record_framing.py)
- [`backend/tests/test_serve_dotenv.py`](../backend/tests/test_serve_dotenv.py)
- [`backend/tests/test_serve_gateway_startup_timeout.py`](../backend/tests/test_serve_gateway_startup_timeout.py)
- [`backend/tests/test_skill_asset_versions.py`](../backend/tests/test_skill_asset_versions.py)
- [`backend/tests/test_skill_evolution_host_integration.py`](../backend/tests/test_skill_evolution_host_integration.py)
- [`backend/tests/test_skills_custom_multiprocess.py`](../backend/tests/test_skills_custom_multiprocess.py)
- [`backend/tests/test_skills_custom_router.py`](../backend/tests/test_skills_custom_router.py)
- [`backend/tests/test_support_bundle.py`](../backend/tests/test_support_bundle.py)
- [`backend/tests/test_tenki_provider.py`](../backend/tests/test_tenki_provider.py)
- [`backend/tests/test_test_config_version_script.py`](../backend/tests/test_test_config_version_script.py)
- [`backend/tests/test_tool_error_handling_middleware.py`](../backend/tests/test_tool_error_handling_middleware.py)
- [`backend/tests/test_trace_middleware.py`](../backend/tests/test_trace_middleware.py)
- [`backend/tests/test_uploads_router.py`](../backend/tests/test_uploads_router.py)
- [`backend/tests/test_web_fetch_relative_links.py`](../backend/tests/test_web_fetch_relative_links.py)
- [`frontend/tests/unit/app/new-agent-save.dom.test.tsx`](../frontend/tests/unit/app/new-agent-save.dom.test.tsx)
- [`frontend/tests/unit/components/workspace/administration/organization-pages.dom.test.tsx`](../frontend/tests/unit/components/workspace/administration/organization-pages.dom.test.tsx)
- [`frontend/tests/unit/components/workspace/agents/agent-tool-groups-knowledge.dom.test.tsx`](../frontend/tests/unit/components/workspace/agents/agent-tool-groups-knowledge.dom.test.tsx)
- [`frontend/tests/unit/components/workspace/capabilities/company-permissions.dom.test.tsx`](../frontend/tests/unit/components/workspace/capabilities/company-permissions.dom.test.tsx)
- [`frontend/tests/unit/components/workspace/workspace-sidebar-frame.dom.test.tsx`](../frontend/tests/unit/components/workspace/workspace-sidebar-frame.dom.test.tsx)

</details>

<details>
<summary>依赖、部署及构建（11）</summary>

- [`.github/skill-review-waivers.v1.json`](../.github/skill-review-waivers.v1.json)
- [`backend/Makefile`](../backend/Makefile)
- [`backend/uv.lock`](../backend/uv.lock)
- [`config.example.yaml`](../config.example.yaml)
- [`docker/dev-entrypoint.sh`](../docker/dev-entrypoint.sh)
- [`docker/provisioner/app.py`](../docker/provisioner/app.py)
- [`frontend/package.json`](../frontend/package.json)
- [`frontend/patches/nextra-theme-docs@4.6.1.patch`](../frontend/patches/nextra-theme-docs@4.6.1.patch)　新增
- [`frontend/pnpm-lock.yaml`](../frontend/pnpm-lock.yaml)
- [`frontend/pnpm-workspace.yaml`](../frontend/pnpm-workspace.yaml)
- [`scripts/serve.sh`](../scripts/serve.sh)

</details>

<details>
<summary>说明与记录（13）</summary>

- [`README.md`](../README.md)
- [`VERSION_HISTORY.md`](../VERSION_HISTORY.md)
- [`backend/AGENTS.md`](../backend/AGENTS.md)
- [`backend/README.md`](../backend/README.md)
- [`backend/packages/harness/sinopharm/sandbox/AGENTS.md`](../backend/packages/harness/sinopharm/sandbox/AGENTS.md)
- [`backend/packages/harness/sinopharm/tools/AGENTS.md`](../backend/packages/harness/sinopharm/tools/AGENTS.md)
- [`deploy/helm/sinopharm/README.md`](../deploy/helm/sinopharm/README.md)
- [`docker/provisioner/README.md`](../docker/provisioner/README.md)
- [`docs/backend_baseline_20261212.md`](../docs/backend_baseline_20261212.md)　新增
- [`docs/security_best_practices_report.md`](../docs/security_best_practices_report.md)　新增
- [`frontend/AGENTS.md`](../frontend/AGENTS.md)
- [`frontend/README.md`](../frontend/README.md)
- [`skills/public/frontend-design/SKILL.md`](../skills/public/frontend-design/SKILL.md)

</details>
