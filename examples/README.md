# 扩展开发示例

从最接近需求的示例开始。每个示例独立声明入口、依赖及提供的能力。复制示例做二次开发时，先检查工具、权限和错误处理契约。

| 示例 | 用途 |
| --- | --- |
| [基础扩展](sinopharm-extension-example/README.md) | 注册工具、网关接口和生命周期 |
| [智能体协作](sinopharm-extension-agent-teams/README.md) | 团队状态、任务委派和协作记录 |
| [知识检索](sinopharm-extension-retrieval/README.md) | 从策略授权到检索结果与引用 |
| [知识管理](sinopharm-extension-knowledge-management/README.md) | 知识库范围、目录字段和处理状态 |
| [脚本工作流](sinopharm-extension-workflows/README.md) | 版本、运行、恢复与人工审核 |
| [分节报告](sinopharm-extension-report-sections/README.md) | 按章节组织长篇生成任务 |

在仓库根目录使用 `make extension-install SOURCE=...` 安装示例。在启用真实提供方前，运行示例的离线测试。
