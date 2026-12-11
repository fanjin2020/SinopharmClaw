"""GitHub webhook dispatcher subpackage.

Splits the inbound-webhook → custom-agent → write-back pipeline into small,
single-purpose modules so each piece can be tested in isolation:

* :mod:`identity` — bot-loop prevention and deterministic thread ids.
* :mod:`triggers` — pure logic deciding whether an event fires an agent.
* :mod:`prompts` — payload → user prompt strings.
* :mod:`registry` — scan custom agents and index them by (repo, event).
* :mod:`app_auth` — GitHub App JWT and installation-token minting.
* :mod:`writeback` — POST comments back to GitHub.
* :mod:`run_policy` — ChannelRunPolicy entry registered into ChannelManager.
* :mod:`dispatcher` — orchestrates all of the above and creates a langgraph run.

The router in :mod:`app.gateway.routers.github_webhooks` is the only consumer
of this package.
"""

# 边效导入: 注册 GitHub 频道的
# ChannelRunPolicy (非互动旗帜，
# recursion_limit 凸起，安装键提供方)所以经理在第
# 一次交货时发现它——和建立 ChannelManager
# 一旦该子包内的任何东西被导入，直接继承注册。
from app.gateway.github import run_policy  # noqa: F401
