"""Fan out a verified GitHub webhook delivery onto the channel bus.

This module replaces the old "build prompt, create thread, run agent,
post comment" one-shot dispatcher.  In the new architecture GitHub is a
first-class :class:`Channel` (see ``app/channels/github.py``):

    POST /api/webhooks/github
        → verify HMAC (route)
        → :func:`fanout_event` (this module)
            • look up bound agents
            • filter bots
            • drop redundant review-comment webhook noise, per binding
            • apply per-binding trigger filter
            • publish one :class:`InboundMessage` per surviving agent
        → ChannelManager picks it up off the bus
            • resolves run params (agent_name comes from message metadata)
            • creates thread / runs lead_agent with the custom-agent name
            • publishes outbound message
        → GitHubChannel.send() posts the reply as a GitHub comment

The webhook handler stays cheap (no langgraph calls) so GitHub's 10-second
delivery timeout is never at risk.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.channels.message_bus import InboundMessage, InboundMessageType, MessageBus
from app.gateway.github.identity import extract_target, resolve_thread_id
from app.gateway.github.prompts import build_prompt
from app.gateway.github.registry import build_github_agent_registry, lookup_agents
from app.gateway.github.triggers import event_should_fire
from deerflow.config.agents_config import GitHubAgentConfig, GitHubTriggerConfig

logger = logging.getLogger(__name__)


def _is_self_event(
    event: str,
    payload: dict[str, Any],
    agent_name: str,
    github: GitHubAgentConfig,
) -> bool:
    """Return True if this event was triggered by *this agent itself*.

    Checks whether ``sender.login`` (with the ``[bot]`` suffix stripped)
    matches one of the agent's self-identities. In order of preference:

    1. ``github.bot_login`` — the explicit GitHub App login this agent
       posts as. Set this when the agent's ``mention_login`` (the handle
       humans type to invoke it) differs from its actual posting identity.
    2. Every ``mention_login`` declared across the agent's bindings — the
       posting identity may match any handle the agent listens for, so we
       aggregate across all bindings, not just the one for the current
       ``(repo, event)``.
    3. The agent's own ``name`` as a final fallback — but ONLY when neither
       of the above is configured. Otherwise a real GitHub user whose
       login happens to equal an agent's directory name would be silently
       dropped here. ``agent.name`` is the same charset as a GitHub login
       (``^[A-Za-z0-9-]+$``), so collisions like ``reviewer`` or ``coder``
       are entirely possible.

    This is the per-agent self-loop gate: we skip events triggered by our
    own bot account (e.g. the coder replying to a PR, which would re-trigger
    the reviewer) but NOT events from other bots like Copilot or CodeRabbit —
    those are legitimate signals the agent should see.
    """
    sender = payload.get("sender") or {}
    if not isinstance(sender, dict):
        return False
    sender_login = sender.get("login")
    if not isinstance(sender_login, str):
        return False

    # 剥去 GitHub bot后缀- ``llm-gateway-ai[bot]`` - ``llm-gateway-ai``.
    if sender_login.endswith("[bot]"):
        sender_login = sender_login[:-5]

    # 建立自我认同的设定:明确 bot_login 获胜，然
    # 后每 mention_login,智能体，就在其约束智
    # 能体的张贴身份是全球性的，所以我们不会局限于当前事件。
    # ``agent.name`` 是一款 TRUE 回
    # 退——只有在没有配置出任何明确内容时才添加，所以设
    # 置 ``bot_login`` 的操作员正确不会不
    # 慎地过滤一个登录与智能体目录名称相匹配的真实用户。
    self_logins: set[str] = set()
    bot_login = github.bot_login
    if isinstance(bot_login, str) and bot_login.strip():
        self_logins.add(bot_login.strip())
    for binding in github.bindings:
        for trigger in binding.triggers.values():
            login = trigger.mention_login
            if isinstance(login, str) and login.strip():
                self_logins.add(login.strip())
    if not self_logins:
        self_logins.add(agent_name)

    return sender_login.lower() in {s.lower() for s in self_logins}


def _is_redundant_review_comment(payload: dict[str, Any]) -> bool:
    """Return True if this ``pull_request_review_comment`` has the *shape*
    of fan-out noise from a ``pull_request_review`` submission: a companion
    inline comment that the review event already covers.

    GitHub fires one ``pull_request_review_comment`` webhook per inline
    comment attached to a review submission, ON TOP OF the single
    ``pull_request_review`` event for the review as a whole. A bot
    reviewer (CodeRabbit routinely posts 20-30 inline comments per review)
    therefore floods the webhook with 20-30 near-duplicate deliveries.

    Each such companion comment carries ``pull_request_review_id`` (the id
    of the review it belongs to) and — the discriminator — no
    ``in_reply_to_id``. ``in_reply_to_id`` is only set when a human (or
    bot) is replying *within* an existing review-comment thread, which is
    a genuine new interaction, not fan-out, and must still fire.

    This mirrors the shape GitHub's REST API has always used for
    review-thread comments (``GET /repos/{owner}/{repo}/pulls/comments``),
    which the webhook ``comment`` object is drawn from:
    ``pull_request_review_id`` is present on every review-thread comment;
    ``in_reply_to_id`` is present only on replies.

    IMPORTANT: a ``True`` result is NOT by itself a "safe to drop" signal —
    see the per-binding gate in :func:`fanout_event`, which only suppresses
    a companion comment for a binding that *also* has its own
    ``pull_request_review`` trigger on the same repo AND whose *resolved*
    trigger does not itself require a mention (see the ``require_mention``
    gap note below) — i.e. an unconditional, independent path to the
    review. A binding that subscribes to ``pull_request_review_comment``
    alone never receives the parent review event, so unconditionally
    dropping its companion comments would be a silent, total loss of the
    review's inline content for it — not noise reduction (PR #4131 review
    feedback from willem-bd / zhfeng).

    ``require_mention`` gap (PR #4131 review, Medium finding, willem-bd —
    second round, against the per-binding gate above): a dual-subscribed
    binding's ``pull_request_review`` trigger is only a *guaranteed*
    independent path when that trigger does not itself gate on
    ``require_mention``. If it does, the paired review event can be
    silently dropped by :func:`app.gateway.github.triggers.event_should_fire`'s
    own mention check against ``review["body"]`` — the review's
    *top-level* summary, which this ``pull_request_review_comment``
    payload never carries (there is no way to see, from a comment
    delivery, what the sibling review's own summary said). A human
    ``@mention`` that lives only inside one inline comment — not the
    review summary — would otherwise be lost twice over: the review event
    is filtered out (``no_mention``) *and* the one inline comment that
    actually carries the mention is dropped here as "redundant", via a
    narrower path than the original bug. The per-binding gate therefore
    additionally requires ``require_mention`` to be false on the paired
    trigger before treating it as coverage. This trades a small amount of
    residual redundancy (an extra companion delivery on occasions when the
    review's own summary happened to carry the mention too, or
    ``allow_authors``/self-event would have let the review through anyway)
    for zero silent loss — the same trade the original fix already made at
    a coarser grain. It deliberately does not attempt to replay
    ``allow_authors`` or an ``actions`` whitelist that might also be
    configured on the paired trigger; those are accepted as out of scope
    for this narrower fix, same as ``self_event``.

    Residual caveat (PR #4131 review, Concern 3, zhfeng): GitHub documents
    ``pull_request_review_id`` on the review-comment schema as nullable
    ("integer or null"), confirming *some* review comments can lack a
    backing review, but public docs do not state whether the "Add single
    comment" UI action (as opposed to a multi-comment review) can ever
    produce a comment with ``pull_request_review_id`` set and
    ``in_reply_to_id`` absent *without* a companion ``pull_request_review``
    event also firing. If that combination is possible, a binding with its
    own ``pull_request_review`` trigger could still lose such a comment
    under the per-binding gate. Confirmed via a real/documented webhook
    payload capture before ruling this out; treat it as an open,
    low-probability risk rather than a settled non-issue. (Distinct from
    the ``require_mention`` gap above: this caveat questions whether the
    paired event fires *at all* for a given delivery shape; the
    ``require_mention`` gap is about a paired event that fires but is then
    filtered by its own trigger config, which the gate now accounts for.)
    """
    comment = payload.get("comment")
    if not isinstance(comment, dict):
        return False
    return comment.get("pull_request_review_id") is not None and comment.get("in_reply_to_id") is None


async def fanout_event(
    bus: MessageBus,
    event: str,
    delivery_id: str,
    payload: dict[str, Any],
    *,
    operator_default_mention_login: str | None = None,
) -> dict[str, Any]:
    """Translate one webhook delivery into N inbound messages.

    Args:
        bus: The channel ``MessageBus`` to publish inbound messages onto.
        event: ``X-GitHub-Event`` header value.
        delivery_id: ``X-GitHub-Delivery`` header value.
        payload: Parsed webhook payload.
        operator_default_mention_login: Optional fallback handle pulled
            from ``channels.github.default_mention_login`` in
            ``config.yaml``. Used in the ``require_mention`` precedence
            chain when neither the trigger nor the agent's
            ``github.bot_login`` declares one. The router resolves this
            from the live channel config and passes it through so the
            dispatcher stays decoupled from ``get_app_config()`` and
            remains testable without a singleton.

    Returns:
        A summary dict for the route response: ``{"matched_agents": [...],
        "fired_agents": [...], "skipped": [{"agent": "...", "reason": "..."}]}``.
        Useful for operator visibility when redelivering events via smee.
    """
    # 1. 摘录仓库，编号。
    target = extract_target(event, payload)
    if target is None:
        logger.info(
            "github_fanout: no (repo, number) target on event=%s delivery=%s, skipping",
            event,
            delivery_id,
        )
        return {"matched_agents": [], "fired_agents": [], "skipped": [{"reason": "no_target"}]}

    repo, number = target

    # 2. 搜索对象。 登记器内部是 mtime- clacted 的，
    #    所以温和的路径是 irdir + stat 的 – 但冷路(
    #    以及操作员编辑后的每个第一次通话) 显示磁盘上的每一
    #    config.yaml。 在两种情况下运行它从事件循环中运行， 这
    #    样一个慢文件系统无法将我们推过 GitHub 10 个超时。
    registry = await asyncio.to_thread(build_github_agent_registry)
    matches = lookup_agents(registry, repo, event)
    if not matches:
        return {"matched_agents": [], "fired_agents": [], "skipped": []}

    matched_names = [m.agent.name for m in matches]
    fired: list[str] = []
    skipped: list[dict[str, str]] = []

    sender_login = (payload.get("sender") or {}).get("login")

    # 3. 重复评论-评论扇出滤镜 — 见: func:
    #    `_is_redundant_review_comment`.
    #    是否 PAYLOAD 有评论扇出外形是
    #    事件属性， 并在此计算一次， 但该扇出外是否安全到
    #    DROP 是个人约束的属性: 只有约束本身也有的
    #    ``pull_request_review`` 触
    #    发这个仓库， WITHOUT 触发本身需要提及，有一
    #    条*保证* 独立的路径来查看审查的内容——所以实际
    #    的压制决定是下面的代理人(紧接自事门),而不是这里。
    #    ``review_trigger_by_binding`` 再利用:func:
    #    `lookup_agents` 与我们刚建立的登记册相对抗——如果在
    #    ``(repo, "pull_request_review")`` 槽中明确
    #    列出该事件，则只出现在 ``triggers:`` 槽中(每捆绑的选择性输
    #    入，见 ``triggers.py`` )——因此，这不会重复任何触发匹配。
    #    逻辑，它正确地被限定为仓库(一个智能体),第二个约束在*
    #    different *仓库上并不算。 它绘制了约束的*解 [:类
    #    `GitHubTriggerConfig` (不仅仅是成员),所以下
    #    面的每个代理大门也可以检查 ``require_mention``
    #    ——见 ``require_mention`` 的空白注解。
    #    :func: `_is_redundant_review_comment`,
    #    因为为什么一个被提及的审查触发器不能被信任
    #    为覆盖 PR #4131审查，中查,willem-bd).
    is_redundant_review_comment = event == "pull_request_review_comment" and _is_redundant_review_comment(payload)
    review_trigger_by_binding: dict[tuple[str, str], GitHubTriggerConfig] = {(m.user_id, m.agent.name): m.trigger for m in lookup_agents(registry, repo, "pull_request_review")} if is_redundant_review_comment else {}

    for match in matches:
        agent = match.agent
        # ``cfg.github`` 每一个匹配的构造中都是非无
        # 的——注册只发出智能体宣布为 ``github:`` 块。
        github = agent.github
        assert github is not None
        trigger = match.trigger

        # 4. 自相机门 — 跳过由此智能体自己的 bot 账户所触发的事件。
        #    其他 bots( copilot, CodeRabbit,
        #    Departbot,.)) 是合法信号和通过。 身份集来自智能
        #    体整体 ``github`` 配置( bot_login 加上
        #    它所宣布的每个 mention_login ), 所以我们不必
        #    重新走这里的束缚。
        if _is_self_event(event, payload, agent.name, github):
            logger.info(
                "github_fanout: agent=%s skipped (reason=self_event, sender=%s)",
                agent.name,
                sender_login,
            )
            skipped.append({"agent": agent.name, "reason": "self_event"})
            continue

        # 5. 触发过滤器——在前面一次计算，而不是在下面更远的自
        #    有闸门之前。 ``default_mention_login``
        #    反射上面 ``_is_self_event``
        #    所用的优先级，然后随着操作员默认从
        #    ``channels.github.default_mention_login``:
        #
        #   1. ``trigger.mention_login`` ——每事的超接(
        #      处理内部 ``event_should_fire``;我们只通过回退。
        #   2. ``github.bot_login`` - 智能体自有App身份。
        #   3. ``operator_default_mention_login`` -从
        #      ``config.yaml`` 起的全球默认值
        #      ``channels.github.default_mention_login``,从路由器中被线通。
        #   4. ``agent.name`` ——最后的回
        #      路回退，所以链条总是解决一些可以使用的东西。
        #
        # 设置" channels.github.default_mention_login "的操作员:
        # 鹿花-相 `` reasonably expects every `` @deerflow-相 `` mention to gate on that handle by default. The previous version of this expression skipped step 3 entirely, so an agent named `` 编码器 `` with `` require_mention: true `` and no per-trigger or per-agent override silently required `` @coder\\倒相提及)
        #
        #
        #
        #
        # ,第 ``@deerflow-bot`` 号)
        #
        # ``github.bot_login`` 由 ``GitHubAgentConfig``
        # 的字段验证器来规范(白空-> None ),因此
        # 这个 ``or`` 链正确地掉入了被错配置 ``bot_login: " "``
        # 的字段来代替比对引用的字段白空字符串。
        # ``operator_default_mention_login`` 是一个平通函数。
        # 参数(不是有效的模型字段),因此此处已规范化
        # explicitly.
        #
        # 计算这里的这个(而不是在它自己的门前的旧位置)
        # ,让下面的冗余审查-评论门也参考判决，以更精
        # 确的跳过理由，而不是总是报告
        # ``redundant_review_comment``,即
        # 使这个约束的触发器会为了一个事件而跳过事件。
        # 无关原因 PR #4131审查，小发现,Willem-bd)。
        # ``event_should_fire`` 是
        # 其论据的一个纯粹的函数，因此计算一次在这里，再用
        # 到下面并不是从旧的第六步位置调用它的行为变化。
        operator_default = (operator_default_mention_login or "").strip() or None
        default_mention_login = github.bot_login or operator_default or agent.name
        fire, reason = event_should_fire(event, payload, trigger, default_mention_login)

        # 6. 重复审查-评论门，每门装订(PR #4131 检讨——
        #    willem-bd/zhfeng.只压制。 THIS 当同时注册时， 绑定的
        #    同义注释 ``pull_request_review`` 上面这
        #    个仓库 AND 扳机是自己的开动器是自己 ``require_mention``
        #    未设置—— i.e它拥有一条无条件的、独立的通往
        #    评论内容让伴评真正重复。 仅注册为
        #    ``pull_request_review_comment``
        #    的绑定内容就完全没有
        #    收到母评事， 因此即使请求数据带有扇出形
        #    状， 仍然在这里发火。 约束其检讨的绑定
        #    需要提及的情况 DOES 也不属于涵盖范围:
        #    这个 ``pull_request_review_comment``
        #    请求数据从来没有携带过审查的顶级机构，所以无法从这里
        #    核实是否真的通过对等审查活动的提及检查——见“......
        #    ``require_mention`` 空白说明:已关闭 :
        #    `_is_redundant_review_comment`.
        #
        #    当这个约束 IS 被压制为多余时，跳跃理由倾向于这个约束本身的触
        #    发裁决(上方第5步为 ``reason``,而不是通用的
        #    ``redundant_review_comment`` 标签，只要
        #    这个裁决是 ALSO 跳跃—— e.g. 这个伴奏自己的
        #    ``pull_request_review_comment`` 触发。
        #    单独需要提及它没有。事件会以任意方式跳
        #    过。这只会使记录的原因更有利于操作员调试
        #    PR #4131 复议， 次要发现,
        #    willem-bd).
        review_trigger = review_trigger_by_binding.get((match.user_id, agent.name))
        if is_redundant_review_comment and review_trigger is not None and not review_trigger.require_mention:
            skip_reason = reason if not fire else "redundant_review_comment"
            logger.info(
                "github_fanout: agent=%s skipped (reason=%s, repo=%s#%s, delivery=%s)",
                agent.name,
                skip_reason,
                repo,
                number,
                delivery_id,
            )
            skipped.append({"agent": agent.name, "reason": skip_reason})
            continue

        # 7. 应用触发过滤器从第五步的判断。
        if not fire:
            logger.info(
                "github_fanout: agent=%s skipped (reason=%s)",
                agent.name,
                reason,
            )
            skipped.append({"agent": agent.name, "reason": reason})
            continue

        # 8. 将 prooper + 发布入境消息建立到总线上。
        prompt = build_prompt(event, payload)
        thread_id = resolve_thread_id(repo, number, agent.name)

        # 我们交出 ChannelManager 决断论会话穿过店里，就这
        # 样 _lookup_thread_id(一) 第一次抵达时的打击
        # 和再利用会话之后的 Webhook 用于同一用途(PR, 智能
        # 体)对。存储密钥是
        # ``("github", repo, f"{number}:{agent_name}")``,所以每个智能体
        # 绑定在同 PR 的"一行"获得自己的"一行"——编码和审
        # 查员"上" ``owner/repo#7`` 从不相撞".
        # (商店接受一个被预先称为会话的ID;管理器将倒
        # 入到_create_thread()的首个版本。
        topic_id = f"{number}:{agent.name}"
        # 输入去除身份 ChannelManager.is_drept_incomplete,
        # 反映稳定的每通消息 id 其他频道印花( Slack) `ts`,电报
        # `message_id`, WeChat/WeCom `message_id`,
        # ),去除后添加到 PR #3584 键入。 ``X-GitHub-Delivery``
        # 实值 GitHub在全球独一无二的每一次交货 GUID; 任意一个
        # 同一事件再交付。 GitHub 没有自动重试
        # 失败的交付——每次再交付都是明确的:
        # repo/App"Redelivers"按钮，
        # REST API,或操作员自己的恢复脚本(参见
        # https://docs.github.com/en/webhooks/using-webhooks/handling-failed-webhook-deliveries).
        # 键入 GUID 让管理器吸收这些重放( 在内存的调试中) TTL
        # - 看见了 ``INBOUND_DEDUPE_TTL_SECONDS``
        # 内 ``app.channels.manager``; 后期
        # 手册“Redelivers”或后期手册网关重新启动不是去除),而是
        # 重运行智能体 (及其真正的副作用， e.g复制 PR 评论). 1
        # 发送风扇通过潜在的N不同拥有用户向N智能体
        # 发送，因此每个消息的ID被范围到(交付，用户，
        # 智能体):一个相同的再发送复制了相同的三
        # 重(dedup),而两个智能体匹配相同的发送
        # ——包括两个不同的用户，每个用户绑定一个。
        # 智能体名称改为: 仓库+活性——保持鲜明的ID并同时保持两种发作。
        # ``ChannelManager._inbound_dedupe_key`` 指数(渠道、
        # workspace_id, chat_id, message_id);
        # workspace_id 财务报告和已审计财务报表 chat_id 两者都是仓库
        # 这儿，所以 match.user_id 唯一能将两个用户分开的就是那个键——看
        # test_dedupe_identity_distinguishes_same_agent_name_across_users.
        # 当头部缺席时左出 None,因此管理器完全如前
        # 地打开(没有去dupe),而不是崩溃不同的交付。
        dedupe_message_id = f"{delivery_id}:{match.user_id}:{agent.name}" if delivery_id else None
        msg = InboundMessage(
            channel_name="github",
            chat_id=repo,
            user_id=sender_login or "github",
            text=prompt,
            msg_type=InboundMessageType.CHAT,
            topic_id=topic_id,
            # owner_user_id 驱动哪个用户将运行
            # 执行的行走方式(海关智能体查询，沙箱，记忆).
            owner_user_id=match.user_id,
            # 管理器的解调器需要的租户密钥(没有一个就关闭
            # 了，以避免两个工作空间倒塌). 仓库是全球独
            # 一无二的，并且始终存在——镜像Telegram/
            # WeChat 在聊天id上键入工作空间。
            workspace_id=repo,
            metadata={
                # 由经理按键的入行式稳定代号——见上文
                # ``dedupe_message_id``.
                "message_id": dedupe_message_id,
                # 管理器内部的正确定制路线智能体:
                # _resolve_run_params (一九七三○年一月一日)拉出这个并写入
                # run_context["agent_name"].
                "agent_name": agent.name,
                # 通过管理器运入 OutboundMessage.metadata,
                # 因此 GitHubChannel.send
                # ()有仓库，数字，安装的日志行上下文，
                # 频道在运行期间不发——智能体自己通过 `gh`.
                "github": {
                    "repo": repo,
                    "number": number,
                    "event": event,
                    "delivery_id": delivery_id,
                    "installation_id": github.installation_id,
                    "recursion_limit": github.recursion_limit,
                    "thread_id": thread_id,
                },
                # 管理员初创路径的定義会话 id:
                # _create_thread 把这个递给
                # client.threads.create(thread_id=.),故同为一相。
                # 仓库，数字)总是将地图映射到相同的位置 LangGraph
                # 会话即使频道存储 JSON 之后的交货通过商店映射再利用它。
                "preferred_thread_id": thread_id,
            },
        )

        logger.info(
            "github_fanout: firing agent=%s repo=%s#%s event=%s reason=%s",
            agent.name,
            repo,
            number,
            event,
            reason,
        )
        await bus.publish_inbound(msg)
        fired.append(agent.name)

    return {
        "matched_agents": matched_names,
        "fired_agents": fired,
        "skipped": skipped,
    }
