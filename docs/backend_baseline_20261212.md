# SinopharmClaw 后端离线基线测试记录

2026 年 12 月 12 日在本机完成。完整修改与发布前待办见[代码审查与修改清单](security_best_practices_report.md)。

## 一、结论

常规组首次出现的 **209 项失败、21 项错误** 均已按原用例标识找到后续通过记录。其中 224 项由 Windows 复测确认，6 项涉及 POSIX 目录访问及技能发布，已在本机 Ubuntu 上执行原验证。阻塞 I/O 组首次失败 1 项，修正后将该组完整重跑两遍，均为 **337 项通过、8 项跳过**。

常规组运行期间仍在修改代码。已收集的测试和导入的模块可能是较早版本，复测使用修正后的文件。常规组全量首轮只运行了一次，本文不把逐项复测相加成另一次全量通过。首次通过的用例也不能代表所有后续改动都有全量覆盖。

## 二、首轮实测

| 组别 | 通过 | 失败 | 错误 | 跳过 | 另行排除 | 警告 | 耗时 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 常规离线组 | 37,176 | 209 | 21 | 2,031 | 14 | 134 | 3 小时 39 分 52 秒 |
| 阻塞 I/O 组 | 336 | 1 | 0 | 8 | 0 | 2 | 1 分 35 秒 |
| 阻塞 I/O 组最后一次完整复测 | 337 | 0 | 0 | 8 | 0 | 2 | 1 分 20 秒 |

常规组收集到 39,445 个用例，选中 39,431 个，排除 14 个标为 `live` 的用例。另有 6 个模块在收集阶段跳过，因此 pytest 汇总及 JUnit XML 含 39,437 条记录。通过、失败、错误和跳过四列之和包含这 6 条，不能再加一次。阻塞 I/O 组另计 345 项。

### 运行环境与口径

- 主组从北京时间 07:58 启动至 11:38 结束，随后串行执行阻塞组。Windows 使用 Python 3.12.2 与 pytest 9.0.3，控制并发以降低峰值内存。主组使用已有隔离环境，代码来自本机 `main` 工作区，起始提交 `d59eb8d`。工作区在开始时已有未提交修改。
- 主组使用下列两个 pytest 入口，工作目录为 `backend`。在项目模块搜索路径中加入后端、运行库及扩展 API。首次运行还记录了详细耗时和 JUnit XML。

```sh
python -m pytest -m "not live" --ignore=tests/blocking_io --continue-on-collection-errors --maxfail=0 --tb=short -vv tests
python -m pytest tests/blocking_io --continue-on-collection-errors --maxfail=0 --tb=short -q
```

- 复测在独立进程中补充 Git Bash、GNU Make、uv、Helm 等工具，并给本机回环地址设置代理例外。依赖升级验证在隔离环境中加载更新的包。Ubuntu 使用 WSL 2 和 Python 3.14.4，按锁文件版本安装相关依赖，临时数据库和目录锁在 Linux 文件系统上执行。
- 仅使用本地样本和模拟服务。没有对业务服务器、实际人员数据库、外部身份提供方或付费模型发起验收。实际 PostgreSQL、Redis、多副本部署及线上模型仍需在有对应配置的环境中验证。没有改动系统级代理、权限、注册表、数据库结构或生产超时。

## 三、复核方法

按 JUnit 中的测试模块、类和带参数的用例名逐条匹配。相同用例运行多次只确认一次。跳过、未收集和排除均不算通过。对 Windows 不支持的技能能力，另查 Ubuntu 运行结果。初次执行时已有部分新代码，因此此报告无法提供纯净历史提交与当前版本的性能对比。

| 复核范围 | 结果 | 解释 |
| --- | --- | --- |
| 账号、审计日志、智能体、组织、人力数据、上传及中间件 | 623 通过，5 跳过 | 在更新后的后端依赖环境复核 |
| 启动器与网关超时 | 27 通过 | 保留 20 秒测试进程上限，模拟时钟，验证真实脚本轮询和清理 |
| 支持包与配置脚本 | 105 通过 | 覆盖环境解析、默认目录和解释器选择 |
| Helm | 100 通过，图表 lint 通过 | 另补跑 Nginx 模板，未向集群部署 |
| 技能扫描与并发回滚 | 393 通过 | 包括线程、子进程与回滚顺序 |
| 技能资产、发布、恢复和 SDK | Ubuntu 131 通过，1 跳过 | 唯一跳过的用例检查非 POSIX 平台行为，已在 Windows 另行通过 |
| Windows 下的发布限制、上传、网页与本地文件 | 184 通过，64 跳过 | 其中五个稳定摘要场景仅在 POSIX 主机运行，Windows 单独检查不支持时的行为 |

另外，Ubuntu 复核了文件搜索、目录列表和原子写入，955 项通过、12 项跳过。Windows 核心回归中跳过的 5 项上传链接与替换测试，在 Ubuntu 中全部通过。这些测试使用本地文件和模拟传输，未连接线上沙箱。

以上复核范围相互重叠，表内数字不能合计。早期 Ubuntu 子进程从 Windows 挂载盘加载依赖，11 个 SDK 用例超过 30 秒。把同一批依赖解包到 Linux 临时目录后，原用例在原时限内通过。未放宽超时或关闭检查。

## 四、首轮失败与错误的文件清单

按初始失败和错误数排序。复测一栏只计入本行初次未通过、随后确实通过的用例。相同模块中原先通过或跳过的用例不计入此列。编号对应[代码审查与修改清单](security_best_practices_report.md)。

| 后端测试文件 | 失败 | 错误 | 已复测通过 | 处理说明 |
| --- | ---: | ---: | ---: | --- |
| [test_extension_manager.py](../backend/tests/test_extension_manager.py) | 38 | 0 | 38 | 使用隔离 uv 和临时仓库，修正 Git 空值恢复影响，见 B5 |
| [test_support_bundle.py](../backend/tests/test_support_bundle.py) | 31 | 0 | 31 | 启动默认目录与配置加载代码复用，见 B12 |
| [test_goal_operation_progress_worker.py](../backend/tests/test_goal_operation_progress_worker.py) | 0 | 21 | 21 | Windows 循环创建与测试网络隔离顺序，见 B5 |
| [test_invoke_acp_agent_tool.py](../backend/tests/test_invoke_acp_agent_tool.py) | 20 | 0 | 20 | 隔离子进程环境，校正产品名并复查超时、取消和回收，见 B3 |
| [test_config_version.py](../backend/tests/test_config_version.py) | 17 | 0 | 17 | 提供隔离的 uv 和锁定依赖，复查升级脚本 |
| [test_read_file_json_result_meta.py](../backend/tests/test_read_file_json_result_meta.py) | 16 | 0 | 16 | 精确保留测试样本换行，见 B10 |
| [test_channel_credential_staging.py](../backend/tests/test_channel_credential_staging.py) | 9 | 0 | 9 | Windows 时间戳与链接处理，见 B6 |
| [test_serve_gateway_startup_timeout.py](../backend/tests/test_serve_gateway_startup_timeout.py) | 6 | 0 | 6 | 启动、超时、清理和慢响应，见 B12 |
| [test_custom_agent.py](../backend/tests/test_custom_agent.py) | 5 | 0 | 5 | 父目录错误、异常对象与响应脱敏，见 B1 |
| [test_serve_dotenv.py](../backend/tests/test_serve_dotenv.py) | 5 | 0 | 5 | 启动配置片段与子进程环境，见 B12 |
| [test_skill_asset_versions.py](../backend/tests/test_skill_asset_versions.py) | 5 | 0 | 5 | Ubuntu 核对稳定摘要，Windows 验证无法复用，见 B19 |
| [test_web_fetch_relative_links.py](../backend/tests/test_web_fetch_relative_links.py) | 5 | 0 | 5 | 无基准地址和不完整网页的相对链接，见 B16 |
| [test_client_live_policy.py](../backend/tests/test_client_live_policy.py) | 4 | 0 | 4 | 补齐 GNU Make，执行策略测试，不访问真实提供方 |
| [test_dev_entrypoint.py](../backend/tests/test_dev_entrypoint.py) | 4 | 0 | 4 | 按脚本命令识别阶段，见 B4 |
| [test_gemini_config_example.py](../backend/tests/test_gemini_config_example.py) | 4 | 0 | 4 | 按模型标识定位示例，见 B4 |
| [test_helm_provisioner_api_key.py](../backend/tests/test_helm_provisioner_api_key.py) | 3 | 0 | 3 | 补全配置密钥与迁移说明 |
| [test_uploads_router.py](../backend/tests/test_uploads_router.py) | 3 | 0 | 3 | 255 字节去重及服务端错误日志，见 B15 |
| [test_bench_deermem_eviction_qa.py](../backend/tests/test_bench_deermem_eviction_qa.py) | 2 | 0 | 2 | Git 环境隔离后复测身份核对 |
| [test_helm_memory_retrieval_index.py](../backend/tests/test_helm_memory_retrieval_index.py) | 2 | 0 | 2 | 示例版本与索引目录配置 |
| [test_mcp_cache_reconciliation.py](../backend/tests/test_mcp_cache_reconciliation.py) | 2 | 0 | 2 | 缓存更新异常提示使用当前产品名，见 B3 |
| [test_memory_documentation.py](../backend/tests/test_memory_documentation.py) | 2 | 0 | 2 | 运行时与指南目录分隔符，见 B8 |
| [test_skills_custom_multiprocess.py](../backend/tests/test_skills_custom_multiprocess.py) | 2 | 0 | 2 | 技能历史并发回滚的原始换行，见 B14 |
| [test_test_config_version_script.py](../backend/tests/test_test_config_version_script.py) | 2 | 0 | 2 | 使用 Windows 可用的 Git Bash，复测升级命令参数传递 |
| [test_atomic_admission_worker.py](../backend/tests/test_atomic_admission_worker.py) | 1 | 0 | 1 | 工作进程并发收尾，独立复测 |
| [test_bench_deermem_eviction_results.py](../backend/tests/test_bench_deermem_eviction_results.py) | 1 | 0 | 1 | Git 环境隔离后复测结果校验 |
| [test_channel_file_attachments.py](../backend/tests/test_channel_file_attachments.py) | 1 | 0 | 1 | 并发附件同名处理及连接关闭，见 B2 |
| [test_channels.py](../backend/tests/test_channels.py) | 1 | 0 | 1 | 无下载地址的渠道消息，见 B2、B17 |
| [test_delta_channel_state.py](../backend/tests/test_delta_channel_state.py) | 1 | 0 | 1 | 随机差分的耗时健康检查，保留原阈值重新执行 |
| [test_dingtalk_channel.py](../backend/tests/test_dingtalk_channel.py) | 1 | 0 | 1 | 本机模拟服务的回环代理例外，见 B5 |
| [test_extension_dependency_sync.py](../backend/tests/test_extension_dependency_sync.py) | 1 | 0 | 1 | 独立工具路径与扩展依赖同步 |
| [test_helm_credentials_key.py](../backend/tests/test_helm_credentials_key.py) | 1 | 0 | 1 | 恢复密钥迁移说明 |
| [test_helm_multi_replica_prereqs.py](../backend/tests/test_helm_multi_replica_prereqs.py) | 1 | 0 | 1 | 补全多副本部署前提 |
| [test_helm_provisioner_replicas.py](../backend/tests/test_helm_provisioner_replicas.py) | 1 | 0 | 1 | 核对部署副本与文档约束 |
| [test_local_sandbox_atomic_writes.py](../backend/tests/test_local_sandbox_atomic_writes.py) | 1 | 0 | 1 | 保留 243 字符文件名，见 B6 |
| [test_mcp_oauth_token_store.py](../backend/tests/test_mcp_oauth_token_store.py) | 1 | 0 | 1 | 多实例慢响应续租，见 B7 |
| [test_memory_updater.py](../backend/tests/test_memory_updater.py) | 1 | 0 | 1 | 相对日期的混合淘汰样本，见 B9 |
| [test_migration_0047_mcp_oauth_tokens.py](../backend/tests/test_migration_0047_mcp_oauth_tokens.py) | 1 | 0 | 1 | 核对历史迁移位于唯一版本链中，见 20 |
| [test_pnpm_script.py](../backend/tests/test_pnpm_script.py) | 1 | 0 | 1 | 保留 Windows 系统工具，见 B10 |
| [test_provisioner_pvc_volumes.py](../backend/tests/test_provisioner_pvc_volumes.py) | 1 | 0 | 1 | 跨平台生成挂载目录，见 B11 |
| [test_skill_evolution_host_integration.py](../backend/tests/test_skill_evolution_host_integration.py) | 1 | 0 | 1 | Ubuntu 发布、撤销、重启，Windows 拒绝不支持的发布方式，见 B18 |
| [test_skill_review_core.py](../backend/tests/test_skill_review_core.py) | 1 | 0 | 1 | 在干净 Git 子进程中核查被跟踪的技能文件 |
| [test_skill_review_waivers.py](../backend/tests/test_skill_review_waivers.py) | 1 | 0 | 1 | 复核两处脚本与原预审版本的语法树和调用点，见 B13 |
| [test_skills_custom_router.py](../backend/tests/test_skills_custom_router.py) | 1 | 0 | 1 | 并发保存和回滚历史，见 B14 |
| [test_skillscan_native.py](../backend/tests/test_skillscan_native.py) | 1 | 0 | 1 | 主机名与 IPv6 格式，见 B14 |
| [test_trace_middleware.py](../backend/tests/test_trace_middleware.py) | 1 | 0 | 1 | 核验管理日志只含操作者、目标、路由模板和结果，见 A3 |
| **常规组合计** | **209** | **21** | **230** | **45 个测试文件** |

阻塞组单列。初次失败的是 [test_channels_ingest.py](../backend/tests/blocking_io/test_channels_ingest.py) 中的附件接收用例。修正涉及 B2 和 B17。最后两次完整阻塞组复测，345 个用例标识均与首次一致。

## 五、尚未验证的范围

常规组首次跳过的 **2,031 条记录** 中，按模块、类名、用例名和参数核对，**600 条**已有单独通过记录，**1,431 条**尚无通过记录。下表按首轮跳过原因的关键词顺序归类，每条只计一次。

| 首个匹配的原因 | 条数 |
| --- | ---: |
| PostgreSQL 及相关环境条件 | 469 |
| Redis 及相关环境条件 | 69 |
| 文件系统、链接、权限或操作系统能力 | 746 |
| 运行依赖、命令或配置缺失 | 30 |
| 其他或未能精确归类的条件 | 117 |
| **常规组合计** | **1,431** |

阻塞组最后一次仍有 **8 项**跳过，涉及 POSIX 工作进程、权限位、SQL 存储、技能捕获和发布条件。另有 14 个真实调用用例按离线口径排除。未把这些项目视为通过。常规组首轮保留 134 条警告，阻塞组的两条警告涉及 WebSocket 依赖的弃用提示。未通过禁用告警或提高生产超时来改变结果。

## 六、使用结果时需要注意

1. Windows 验证了非 POSIX 主机拒绝自动发布、技能摘要不可复用及原文件保持不变。Linux 验证了稳定摘要、实际发布、撤销、重启和历史回滚。这两类结果应分别解释。
2. 本轮验证用于本机代码回归。发布前仍需验证 PostgreSQL 多连接并发、Redis 队列和部署侧权限，核对报告中列出的依赖告警。
3. 记录仅列出用例范围、数字和处理依据，避免把包含路径、环境变量或测试输入的原始日志复制到仓库。
