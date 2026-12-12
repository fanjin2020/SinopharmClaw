"""Shared runtime protocol constants."""

DEFAULT_SKILLS_CONTAINER_PATH = "/mnt/skills"

# 框架拥有的占位符是模型约束请求(问题#5328)中一个被滑走
# ``write_file`` 请求数据的中间软件的“工具输出预算”替代
# 物，而 ``write_file`` 拒绝回写(问题#7319)。
# 该模型偶尔会模仿其自身被滑走的历史，并将占位符作为内容提交，留下
# 一个~200-byte交付品。该模型可以采取行动的拒绝就是被放弃。
# 表达和拒绝都来自此字符串，所
# 以措辞不能与守护符同步出错。
WRITE_ELISION_PLACEHOLDER_TEMPLATE = "[content elided: {chars} chars; this write_file call succeeded and the file was read or modified again afterwards, so the on-disk file is the current version; call read_file on its path to see it]"

# 仅主机/ 每运行的能力。 保持此依赖性: 运行时
# 工人在导入此密钥时， 不得初始化工具/ 洗手包。
CONVERSATION_READER_CONTEXT_KEY = "__conversation_reader"
HR_DATABASE_READER_KEY = "__hr_database_reader"
CONVERSATION_TOOL_USE = "deerflow.tools.conversation:read_conversation"
# 由此工具的工具输出预算条目网关来表示读者页面的大小。
CONVERSATION_TOOL_NAME = "read_conversation"

# 隐藏子目录会话输出目录下), 包含浏览器工具的逐
# 步截图。 这些是瞬间活进程框架， 而不是可交付的，
# 因此工作空间变化扫描仪排除了此目录。 浏览器工
# 具( 在此写入) 和扫描器( 忽略它) 都导入了
# 这个单一的真理源， 这样名称无法在它们之间漂移。
BROWSER_FRAMES_DIRNAME = ".browser-frames"

# 默认子目录会话输出预算中间软件持续超大小工具输
# 出。 这些是模型通过 ``read_file``
# 读取的流程反馈( 预算预览包含参考文献),
# 而不是可交付内容， 因此工作空间变化扫描
# 仪排除了此目录， 运行的交付验证从未算作已生成
# 。预算中间软件的默认值 ``storage_subdir``
# 和扫描仪都导入了这个单一的真假源，所以名称不能在它们
# 之间漂移。一个自定义配置的 ``storage_subdir``
# 被线程通过快照抓取作为额外的被排除的目录名来进行。
TOOL_RESULTS_DIRNAME = ".tool-results"

# 隐藏目录在一个会话由 stdio 拥有的工作空间 MCP
# 运行时间。默认的子进程临时目录位于 ``.mcp/tmp``;
# 这些文件是进程-内部状态，而不是工作空间可交付，
# 因此工作空间-更改扫描仪排除了整个保留命名空间。 MCP
# 发射路径和扫描仪共享此名称， 因此写入和过滤不能漂移。
MCP_INTERNAL_DIRNAME = ".mcp"

# 默认子进程临时子目录被固定在 stdio MCP 环境 ``TMPDIR``
# / ``TMP`` / ``TEMP``。 双子进程启动路径( 持久性
# 会话和背景任务呼叫) 导入此选项， 而不是将后缀本身组合起来。 在此将进程临
# 时目录( 与其 cwd ) 固定在其中， 使工具写入 ``os.tmpdir()``
# / ``tempfile.gettempdir()`` 内地。
# 挂载的用户数据树，其输出由沙盒/艺术 API
# 所可解析出——而不是在无法到达的主机临时路径上。
MCP_TMP_SUBDIR = f"{MCP_INTERNAL_DIRNAME}/tmp"

# 默认超时( 秒) 用于 MCP 服务器的启动: 工具发现(
# 子进程产物+初始化 + 工具/ 列表) 和持续会话初始化。
# 挂起的 stdio 服务器 e.g 被封禁在软件包下载或服务
# 器上， 并且从未初始化) 否则会永远阻断智能体构造 —— 在
# 网关事件循环上， 整个进程。 per- server 覆盖是
# ``mcpServers.<name>.session_init_timeout``; ``None`` 禁用超时。
DEFAULT_MCP_SESSION_INIT_TIMEOUT = 60.0

# 持久 MCP 任务存储/协议限制。 运行时验证器和 ORM
# 使用相同的常数，因此 SQLite 不能接受后来
# PostgreSQL 在其 VARCHAR 边界上拒绝的值。
MCP_TASK_SERVER_NAME_MAX_LENGTH = 128
MCP_TASK_REMOTE_ID_MAX_LENGTH = 255
MCP_TASK_NAME_MAX_LENGTH = 255
MCP_TASK_RESULT_ARTIFACT_MAX_BYTES = 65_536
MCP_TASK_POLL_AFTER_MAX_SECONDS = 86_400

# 模糊的运行- 活动信封限制。 运行时定义和定义 ORM 两
# 者都从此无依赖模块导入这些模块， 这样下层就不需要初始化
# deerflow.runtime 只是为了验证存储限制。
RUN_EVENT_TYPE_MAX_LENGTH = 32
RUN_EVENT_CATEGORY_MAX_LENGTH = 16

# 工作空间变化产生在运行时地层下方，因此它们持续
# 的事件身份也生活在这里，而不是运行时事件目录。
WORKSPACE_CHANGES_EVENT_TYPE = "workspace_changes"
WORKSPACE_CHANGES_EVENT_CATEGORY = "workspace"
