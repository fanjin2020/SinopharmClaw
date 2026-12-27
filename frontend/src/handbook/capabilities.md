# 平台能力地图与按角色导航

> **本章用途**：一张全景地图，帮你快速看懂国药云智全部功能模块、对应菜单路径、核心价值以及“不同岗位的人应该重点看哪些章节”。

---

## 一、平台总体架构一览

国药云智围绕 **“数据可信、权限严密、技能复用、智能调度、生产可控”** 五大目标，自底向上分为五层协同运作：

![国药云智系统总体架构图](/handbook/architecture.png)

1. **生产级底座层**：`PostgreSQL 15` 承载全部业务元数据与对话检查点 + `Redis 6` 承载分布式关账缓存、Lua 原子查询预算与登录防爆破限流 + `.sinopharm` 统一运行时目录。
2. **组织与权限治理层**：统一组织架构树、角色权限矩阵（菜单权 + 功能权 + 数据范围行级隔离 + 最小披露人数保护）。
3. **应用、数据源与指标层**：多数据库只读接入、API 健康与 Schema 漂移主动检测、标准指标模板（基础/复合/比率）、批量影子回归（单位归一化）、组织树逐级部门下钻、跨库联合指标。
4. **业务技能与知识层**：业务技能工坊（智能访谈、6 大模板、4 步就绪度、帕累托/LMDI 量价瀑布/MAD 偏离检验、制度红线联动、强制逐组对账、版本退役/安全撤销）+ 企业知识库。
5. **智能体与调度交互层**：多岗位专业智能体（4 大模板 + 30 天健康度）+ SC-Router 3 智能调度中心（8 项就绪度、白盒分差归因、批量 A/B 模型对比、多步只读组合调度）+ 对话工作台。

---

## 二、全菜单模块与手册章节 1 对 1 对照表

> 随时在系统左侧主导航点击 **「使用手册」**（`/workspace/handbook`）即可在线查阅图文指南：

![在线操作手册入口示意](/handbook/10_handbook_ui.png)

| 菜单模块                 | 路由路径                                               | 核心能力摘要                                                                    | 对应精讲章节                                               |
| ------------------------ | ------------------------------------------------------ | ------------------------------------------------------------------------------- | ---------------------------------------------------------- |
| **快速上手与总览**       | `/workspace/handbook/start`                            | 登录与首次初始化、核心术语翻译、30 分钟全链路配置路线图                         | [快速上手与全局导览](/workspace/handbook/start)            |
| **对话工作台**           | `/workspace/chats/new`                                 | 自然语言查数、证据号核验、附件分析、制度问答、追问技巧                          | [对话工作台使用指南](/workspace/handbook/workspace)        |
| **业务技能工坊**         | `/workspace/studio`                                    | 4 大标签页全解、智能访谈/6 大模板、对账审批、**8 大复杂场景实战案例**           | [业务技能工坊与 8 大案例](/workspace/handbook/studio)      |
| **知识库与文档学习**     | `/workspace/learning`                                  | 制度文档上传、切片检索配置、向业务技能工坊输出红线条款                          | [知识库与制度管理](/workspace/handbook/learning)           |
| **组织架构与成员**       | `/workspace/admin/organization`                        | 公司/部门树维护、成员与岗位绑定、编码映射基础                                   | [组织架构与成员管理](/workspace/handbook/organization)     |
| **角色与权限管理**       | `/workspace/admin/permissions`                         | 功能菜单权、数据范围（本人/本部门/本公司/跨公司）行级隔离                       | [角色与数据权限管理](/workspace/handbook/permissions)      |
| **应用与数据源治理**     | `/workspace/admin/applications`                        | 建应用、接 MySQL/PG/Oracle/SQLServer、数据源治理开关、Schema 漂移检测、关账控制 | [应用与数据源治理](/workspace/handbook/applications)       |
| **指标中心与联合分析**   | `/workspace/admin/applications`                        | 基础/复合/比率指标、批量影子回归、组织树逐级下钻、跨应用联合指标、健康度评分卡  | [指标与联合分析中心](/workspace/handbook/metrics)          |
| **智能体与调度中心**     | `/workspace/admin/agents` & `/workspace/admin/routing` | 建数字员工、4 大模板、30 天健康度、SC-Router 3、白盒归因、批量 A/B 对比         | [智能体与智能调度中心](/workspace/handbook/agents-routing) |
| **管理总览、审计与运维** | `/workspace/admin` / `usage` / `audit` / `runtime`     | 实时仪表盘、Token 账单、合规审计、合并后的运行限制与对话策略、PG+Redis 生产运维 | [运营监控与生产运维](/workspace/handbook/operations)       |

---

## 三、按角色推荐阅读路径（各取所需，不浪费时间）

- **如果你是普通业务人员 / 管理层（只想查数、看报表、问制度）**：
  - 必看：[对话工作台使用指南](/workspace/handbook/workspace) → [业务技能工坊（“执行技能”部分）](/workspace/handbook/studio)
- **如果你是业务骨干 / 财务或人力分析师（负责搭指标、做技能月报）**：
  - 必看：[指标与联合分析中心](/workspace/handbook/metrics) → [业务技能工坊与 8 大复杂案例](/workspace/handbook/studio) → [知识库与制度管理](/workspace/handbook/learning)
- **如果你是平台管理员 / IT 实施运维（负责从零部署、接库、管权限、调优调度）**：
  - 按顺序通读：[快速上手](/workspace/handbook/start) → [组织架构](/workspace/handbook/organization) → [角色与权限](/workspace/handbook/permissions) → [应用与数据源](/workspace/handbook/applications) → [智能体与调度](/workspace/handbook/agents-routing) → [运营监控与生产运维](/workspace/handbook/operations)

## 对比和恢复自定义技能正文

1. 用有权管理该技能的账号进入能力中心，打开本人自定义技能详情，查看正文。若已加密，先按原有流程验证本人身份。
2. 点「版本历史」，选择一次修改，先核对本次修改前的内容和当前内容。长文可以左右对照。
3. 确定要恢复后点「恢复此版本」。系统重新检查管理权限、版本和内容。其他人或另一窗口已保存新版本时，刷新并再次比较。
4. 恢复后重新打开正文，检查需要的段落，再用一个不含真实业务数据的例子试用。恢复只影响 SKILL.md，不会还原附件或切换启用状态。

例如修改月报说明后遗漏了金额单位要求，选中删除该段的变更，检查恢复预览包含单位说明后再操作。只有共享使用权的账号不能据此读取受限正文。业务技能工坊的审批和发布版本仍由工坊管理。
