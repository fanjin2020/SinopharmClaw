import copy
import logging
import os

from langchain.chat_models import BaseChatModel
from langchain_openai.chat_models.base import BaseChatOpenAI

from deerflow.config import get_app_config
from deerflow.config.app_config import AppConfig
from deerflow.models.reasoning import ReasoningContract, ReasoningPolicyError, resolve_reasoning_contract, resolve_reasoning_request
from deerflow.reflection import resolve_class
from deerflow.tracing import build_tracing_callbacks

logger = logging.getLogger(__name__)

# 描述配置而非配置提供方客户端的字段 ``ModelConfig``,
# 在构建者看到配置之前，它们会被剥离。
_MODEL_METADATA_FIELDS: frozenset[str] = frozenset(
    {
        "use",
        "name",
        "display_name",
        "aliases",
        "description",
        "supports_thinking",
        "supports_reasoning_effort",
        # 声明推理合同(问题#5073;常
        # 态层所消耗，从未有提供方克瓦克).
        "reasoning",
        "when_thinking_enabled",
        "when_thinking_disabled",
        "thinking",
        "supports_vision",
        # 运行时间/ UI 元数据用于上下文指示器大
        # 小。 提供方客户端不接受这个模型构建者论证。
        "context_window",
        # 仅演示元数据(由控制台成本显示所消耗)
        # ——绝对不能到达提供方客户端，该客户端会
        # 将未知的克瓦格转发到完成请求请求数据。
        "pricing",
        "request_admission",
    }
)


def _deep_merge_dicts(base: dict | None, override: dict) -> dict:
    """Recursively merge two dictionaries without mutating the inputs."""
    merged = dict(base or {})
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge_dicts(merged[key], value)
        elif isinstance(value, dict):
            # 复制，不要用别名: *override * 通常是一个从缓存 ``ModelConfig``
            # 直接取出(参见 ``_merge_settings`` )的模板。
            merged[key] = copy.deepcopy(value)
        else:
            merged[key] = value
    return merged


# 两种拼写 vLLM /Quen聊天-template思维开关: 后传
# ``thinking`` 别名 DeerFlow 先被记载为"出"和"出"
# ``enable_thinking``, vLLM 的"出"推理解说
# ``VllmChatModel`` 将别名刻入"出"
# ``enable_thinking`` 上。其他OpenAI相容的类将两键都按正文转发。
_VLLM_THINKING_SWITCHES = ("thinking", "enable_thinking")


def _vllm_disable_chat_template_kwargs(chat_template_kwargs: dict) -> dict:
    """Build the disable payload for vLLM/Qwen chat template kwargs."""
    return {key: False for key in _VLLM_THINKING_SWITCHES if key in chat_template_kwargs}


def _merge_settings(settings: dict, payload: dict) -> None:
    """Deep-merge *payload* into the constructor settings in place.

    Nested dicts (``extra_body``, ``thinking``, ``chat_template_kwargs``) merge
    recursively so a synthesized thinking block never clobbers unrelated keys an
    operator put beside it (e.g. GLM's ``extra_body.tool_stream``).
    """
    for key, value in payload.items():
        if isinstance(value, dict) and isinstance(settings.get(key), dict):
            settings[key] = _deep_merge_dicts(settings[key], value)
        elif isinstance(value, dict):
            # 绝不要将模板本身的绘图(或稍后的编辑)交给构造者:
            # 有效载荷直接来自缓存 ``ModelConfig``,
            # 共享的参考信息会将一个调用调整泄露给以后每隔
            # ``create_chat_model`` 该剖面图。
            settings[key] = copy.deepcopy(value)
        else:
            settings[key] = value


def _chat_template_kwargs(settings: dict) -> dict | None:
    """``settings["extra_body"]["chat_template_kwargs"]`` when both levels are mappings, else ``None``."""
    extra_body = settings.get("extra_body")
    if not isinstance(extra_body, dict):
        return None
    chat_template_kwargs = extra_body.get("chat_template_kwargs")
    return chat_template_kwargs if isinstance(chat_template_kwargs, dict) else None


def _merge_thinking_payload(settings: dict, payload: dict) -> None:
    """Deep-merge a thinking on/off *payload*, keeping its vLLM switch authoritative.

    Keys are never removed: a template can only add or override, so a profile's
    unrelated ``extra_body`` / ``chat_template_kwargs`` entries survive in both
    directions. The one thing a plain deep merge gets wrong is the vLLM switch,
    which has two spellings (see ``_VLLM_THINKING_SWITCHES``): a profile that
    spells it differently from the payload (base ``enable_thinking: false``,
    template ``thinking: true``) would keep both keys with opposite values, and
    whichever key the server reads might be the profile's. So after merging, the
    value the payload declares is mirrored onto the *other* spelling when the
    profile carries it. Both keys then agree: ``VllmChatModel`` collapses them to
    ``enable_thinking``, and a plain OpenAI-compatible class sends both, so the
    server sees the payload's intent under whichever name it honors. No spelling
    is invented (a template using only ``thinking`` never grows
    ``enable_thinking``), and a payload that spells both itself is left as
    written. Non-mapping template values are forwarded unchanged, as before.

    Deep-merging also means a template cannot *remove* a key by omitting it:
    a base ``extra_body.thinking.budget_tokens`` survives a disable template
    that only sets ``thinking.type: disabled``. Enable-only keys therefore
    belong in ``when_thinking_enabled``, not in the profile's base settings.
    """
    _merge_settings(settings, payload)
    payload_kwargs = _chat_template_kwargs(payload)
    merged_kwargs = _chat_template_kwargs(settings)
    if payload_kwargs is None or merged_kwargs is None:
        return
    declared = {key: payload_kwargs[key] for key in _VLLM_THINKING_SWITCHES if key in payload_kwargs}
    if len(declared) != 1:
        return
    value = next(iter(declared.values()))
    # 入地安全: ``_merge_settings`` / ``_deep_merge_dicts`` 复
    # 制了他们所储存的每一个模板映射，所以 ``merged_kwargs`` 从来不是被被配置者自己的地条。
    for key in _VLLM_THINKING_SWITCHES:
        if key not in declared and key in merged_kwargs:
            merged_kwargs[key] = value


def _set_dotted_setting(settings: dict, path: str, value: object) -> None:
    """Write *value* at a dotted *path* (``reasoning_effort`` or ``extra_body.thinking.effort``)."""
    head, _, rest = path.partition(".")
    if not rest:
        settings[head] = value
        return
    nested: dict = {}
    cursor = nested
    parts = rest.split(".")
    for part in parts[:-1]:
        cursor[part] = {}
        cursor = cursor[part]
    cursor[parts[-1]] = value
    _merge_settings(settings, {head: nested})


def _infer_dialect(effective_wte: dict) -> str:
    """Infer the thinking payload dialect from a ``when_thinking_enabled`` template.

    Mirrors the historical disable-path heuristics so ``dialect: auto`` behaves
    like the legacy factory did for the same template shape.
    """
    extra_body = effective_wte.get("extra_body")
    if not isinstance(extra_body, dict):
        # ``ModelConfig.when_thinking_enabled``
        # 接受未经验证的巢值，因此一个真实的不映射 ``extra_body`` 达
        # 到了这个高压。就像一个 null 值，它携带了没有请求数据形状的来推断出。
        extra_body = {}
    thinking = extra_body.get("thinking")
    if isinstance(thinking, dict) and thinking.get("type"):
        return "openai_extra_body"
    chat_template_kwargs = extra_body.get("chat_template_kwargs") or {}
    if isinstance(chat_template_kwargs, dict) and any(key in chat_template_kwargs for key in _VLLM_THINKING_SWITCHES):
        return "vllm_chat_template"
    native_thinking = effective_wte.get("thinking")
    if isinstance(native_thinking, dict) and native_thinking.get("type"):
        return "anthropic"
    if "reasoning" in effective_wte:
        return "ollama"
    return "none"


def _vllm_toggle_chat_template_kwargs(chat_template_kwargs: dict, *, enabled: bool) -> dict:
    """Mirror whichever vLLM/Qwen switch the template declares; default to ``enable_thinking``."""
    toggled = {key: enabled for key in _VLLM_THINKING_SWITCHES if key in chat_template_kwargs}
    return toggled or {"enable_thinking": enabled}


def _dialect_payload(dialect: str, *, enabled: bool, chat_template_kwargs: dict | None = None) -> dict:
    """Constructor settings that switch thinking on or off for one payload dialect."""
    if dialect == "openai_extra_body":
        return {"extra_body": {"thinking": {"type": "enabled" if enabled else "disabled"}}}
    if dialect == "anthropic":
        return {"thinking": {"type": "enabled" if enabled else "disabled"}}
    if dialect == "vllm_chat_template":
        return {"extra_body": {"chat_template_kwargs": _vllm_toggle_chat_template_kwargs(chat_template_kwargs or {}, enabled=enabled)}}
    if dialect == "ollama":
        return {"reasoning": enabled}
    return {}


def _apply_legacy_thinking_settings(
    settings: dict,
    model_config,
    *,
    thinking_enabled: bool,
    has_thinking_settings: bool,
    effective_wte: dict,
    requested_reasoning_effort: str | None,
    is_codex_model: bool,
) -> None:
    """Historical thinking/effort payload path for profiles without a ``reasoning:`` contract.

    Kept as-is so existing configurations retain their behavior (issue #5073
    acceptance criterion), including the synthesized ``reasoning_effort=minimal``
    on the OpenAI-compatible disable path that the contract path drops. The one
    deliberate change is how the operator's templates are applied: both
    ``when_thinking_enabled`` and ``when_thinking_disabled`` used to be
    ``dict.update``-ed onto the settings, so a template's ``extra_body`` replaced
    the profile's whole ``extra_body`` and silently dropped sibling keys such as
    GLM's ``tool_stream``. Both now go through ``_merge_thinking_payload`` like
    the synthesized ``extra_body`` disable payloads and the contract path: keys
    are never removed (so enable-only keys such as ``budget_tokens`` belong in
    ``when_thinking_enabled``, not in the base ``extra_body``), template values
    win on conflicts, and the template's vLLM switch stays authoritative across
    its two spellings. The native-Anthropic disable still assigns
    ``settings["thinking"]`` outright: that mapping is a tagged union keyed by
    ``type``, and nothing else lives beside it at the top level.
    """
    if requested_reasoning_effort is not None and not is_codex_model:
        settings["reasoning_effort"] = requested_reasoning_effort
    if thinking_enabled and has_thinking_settings and effective_wte:
        _merge_thinking_payload(settings, effective_wte)
    if not thinking_enabled:
        if model_config.when_thinking_disabled is not None:
            # 用户提供的禁用设置在冲突上获胜。配置键存活了下来。
            _merge_thinking_payload(settings, model_config.when_thinking_disabled)
        elif has_thinking_settings and ((effective_wte.get("extra_body") or {}).get("thinking") or {}).get("type"):
            # OpenAI相容网关:思维被巢于 extra_body 下。
            _merge_thinking_payload(settings, {"extra_body": {"thinking": {"type": "disabled"}}})
            settings["reasoning_effort"] = "minimal"
        elif has_thinking_settings and (disable_chat_template_kwargs := _vllm_disable_chat_template_kwargs((effective_wte.get("extra_body") or {}).get("chat_template_kwargs") or {})):
            # vLLM 使用聊天模板 kwargs来进行开/关思维。
            _merge_thinking_payload(settings, {"extra_body": {"chat_template_kwargs": disable_chat_template_kwargs}})
        elif has_thinking_settings and (effective_wte.get("thinking") or {}).get("type"):
            # 原生 langchain_anthropic: 思维是直接构造参数
            settings["thinking"] = {"type": "disabled"}


def _apply_contract_thinking_settings(
    settings: dict,
    contract: ReasoningContract,
    model_config,
    *,
    thinking_enabled: bool,
    effective_wte: dict,
    requested_reasoning_effort: str | None,
    codex_handles_generic_effort: bool,
) -> None:
    """Thinking/effort payload path for profiles that declare a ``reasoning:`` contract.

    ``thinking_enabled`` and ``requested_reasoning_effort`` are the *resolved*
    values from :func:`resolve_reasoning_request`, so a required-thinking model
    never enters the disable branch and the effort value is already one the
    provider accepts.

    * Enabled: the dialect's enable payload deep-merged under the operator's
      ``when_thinking_enabled`` / ``thinking`` template (template wins), plus
      ``clear_thinking`` when the contract states a history requirement and the
      dialect nests thinking under ``extra_body``.
    * Disabled: ``when_thinking_disabled`` when present, else the dialect's
      disable payload. No effort value is ever synthesized here.
    * Effort: written last at ``effort.path`` so a validated request wins over
      a template value; ``None`` leaves any profile/template value in place. A
      model without an effort contract never forwards ``reasoning_effort``.
    """
    dialect = contract.dialect if contract.dialect != "auto" else _infer_dialect(effective_wte)
    # 双向镜视器以 vLLM 为单位切换模板，因此使用旧 ``thinking``
    # 键的模板也从未增长 ``enable_thinking``.
    # ``when_thinking_enabled`` 持有未经验证的巢值:一个真实的不映
    # 射 ``extra_body`` 没有 ``chat_template_kwargs``
    # 镜像，被作为缺席处理，就像 null 所值的 ``or {}`` 默认已经覆盖了。
    extra_body = effective_wte.get("extra_body")
    chat_template_kwargs = (extra_body.get("chat_template_kwargs") or {}) if isinstance(extra_body, dict) else {}
    if thinking_enabled:
        payload = _deep_merge_dicts(_dialect_payload(dialect, enabled=True, chat_template_kwargs=chat_template_kwargs), effective_wte)
        if contract.history is not None and dialect == "openai_extra_body":
            payload = _deep_merge_dicts(payload, {"extra_body": {"thinking": {"clear_thinking": contract.history == "clear"}}})
        _merge_thinking_payload(settings, payload)
    elif model_config.when_thinking_disabled is not None:
        _merge_thinking_payload(settings, model_config.when_thinking_disabled)
    else:
        _merge_thinking_payload(settings, _dialect_payload(dialect, enabled=False, chat_template_kwargs=chat_template_kwargs))
    if contract.effort is None or contract.effort.path != "reasoning_effort":
        # 定制路径是本合同唯一的努力线格式。
        # 将 model_overrides 提供的通用密钥和
        # ModelConfig 在负载时间验证后变换的 Stale 设置放下。
        settings.pop("reasoning_effort", None)
    if contract.effort is not None and requested_reasoning_effort is not None and not codex_handles_generic_effort:
        _set_dotted_setting(settings, contract.effort.path, requested_reasoning_effort)


def _declares_api_base(model_class: type) -> bool:
    """Whether *model_class* declares ``api_base`` as its own constructor field.

    ``langchain_deepseek:ChatDeepSeek`` (and therefore ``PatchedChatDeepSeek``) does, so for it
    ``api_base`` is the canonical endpoint key and must be passed through untouched. Every other
    ``BaseChatOpenAI`` subclass inherits only ``openai_api_base`` (alias ``base_url``).
    """
    return "api_base" in getattr(model_class, "model_fields", {})


def _normalize_openai_base_url(model_class: type, model_settings_from_config: dict) -> None:
    """Map the common ``api_base`` alias to ``base_url`` for OpenAI-compatible clients.

    ``BaseChatOpenAI`` subclasses accept the OpenAI endpoint override as ``base_url`` (with
    ``openai_api_base`` as a legacy alias). Several providers in ``config.example.yaml`` use
    ``api_base`` for *other* model classes, so users frequently copy ``api_base`` onto such a model
    by mistake. Because ``ModelConfig`` is ``extra="allow"``, the bad key is not caught at
    config-load time — it is forwarded to the constructor, which does not reject it but transfers it
    into ``model_kwargs``; that is then spread into every ``Completions.create()`` call and rejected
    by the OpenAI SDK at *request* time with an opaque ``unexpected keyword argument 'api_base'``
    error (and the endpoint override is silently dropped). Rename it here so the model works as the
    user intended.

    Gated on ``issubclass(model_class, BaseChatOpenAI)`` rather than a class-path allowlist, so any
    OpenAI-compatible subclass is covered automatically — the divert-and-crash behaviour is a
    property of the base class, not of the two paths that used to be listed. Classes that declare
    ``api_base`` themselves are skipped: there the key is canonical, not a typo.
    """
    if not issubclass(model_class, BaseChatOpenAI) or _declares_api_base(model_class):
        return
    if "api_base" not in model_settings_from_config:
        return
    if "base_url" in model_settings_from_config or "openai_api_base" in model_settings_from_config:
        # 已存在的 Canonical 密钥。 放下别名来避免重复的刻录 kwarg。
        model_settings_from_config.pop("api_base", None)
        logger.warning("Model config sets both an endpoint key (base_url/openai_api_base) and 'api_base'; using the former and ignoring 'api_base'.")
        return
    model_settings_from_config["base_url"] = model_settings_from_config.pop("api_base")
    logger.debug("Normalized model config key 'api_base' -> 'base_url' for OpenAI-compatible client.")


def _warn_unknown_model_settings(model_class, model_name: str, model_settings_from_config: dict) -> None:
    """Warn about config keys the OpenAI client will silently divert into ``model_kwargs``.

    ``ModelConfig`` is ``extra="allow"``, so a typo'd key (e.g. ``maxx_tokens``) is not caught at
    config-load time. LangChain's OpenAI client does not reject an unknown constructor kwarg — it
    emits a ``UserWarning`` and transfers the key into ``model_kwargs``, which is then spread into
    every ``Completions.create()`` call and rejected by the OpenAI SDK at *request* time with an
    opaque ``unexpected keyword argument`` error that is very hard to trace back to a config typo.

    This turns that latent failure into an explicit, actionable log line at model-build time. It is
    **scoped to the OpenAI-compatible family** — that is where the ``model_kwargs``
    divert-and-crash behavior occurs and where the known field/alias set is accurate. The family is
    ``issubclass(model_class, BaseChatOpenAI)``: the divert is implemented in that base class, so
    every subclass inherits it. Other providers (e.g. ``ChatAnthropic``) route extra kwargs
    differently and would false-positive against this allow-list, so they are intentionally left
    alone. Best-effort and non-fatal: it only fires when the class exposes a pydantic
    ``model_fields`` schema, treats both field names and their aliases as valid, and allow-lists the
    standard passthrough kwargs the factory injects and the OpenAI client accepts.
    """
    if not issubclass(model_class, BaseChatOpenAI):
        return
    known = getattr(model_class, "model_fields", None)
    if not known:
        return
    valid_names = set(known.keys())
    for field in known.values():
        alias = getattr(field, "alias", None)
        if alias:
            valid_names.add(alias)
    # 工厂注射的标准克瓦格或 OpenAI 客户接受超出申报的字段。
    valid_names |= {
        "model",
        "model_kwargs",
        "extra_body",
        "default_headers",
        "default_query",
        "stream_usage",
        "stream_chunk_timeout",
        "reasoning_effort",
    }
    unknown = sorted(k for k in model_settings_from_config if k not in valid_names)
    if unknown:
        logger.warning(
            "Model '%s' (%s): config key(s) %s are not recognized parameters of the model class and will be forwarded as-is; this may raise at request time. Check for typos (e.g. 'maxx_tokens' -> 'max_tokens').",
            model_name,
            getattr(model_class, "__name__", "?"),
            unknown,
        )


# OpenAI 兼容流式传输响应的默认块- gap 预算。
#
# 朗链-openai在这么多秒后就上升了 ``StreamChunkTimeoutError``,
# 却没有得到一个块。它自身的默认值是120s,这对推理模型
# DeepSeek - R1,杜拜思维， GPT -5)来说太激进了。它们的第一块
# 可以合法地取回90~150s。 我们默认为240s,因此流出层很少在长时间思维
# 中暂停。 LLMERORHandlingMiddleware 仍然在重复运行。
# 如果出现真正的停顿， (预算=2) 用户可以在 config.yaml 中推翻每个模型。
_DEFAULT_STREAM_CHUNK_TIMEOUT_SECONDS: float = 240.0


def _apply_stream_chunk_timeout_default(model_class: type, model_settings_from_config: dict) -> None:
    """Inject a generous ``stream_chunk_timeout`` for OpenAI-compatible clients.

    ``stream_chunk_timeout`` is a field of langchain-openai's ``BaseChatOpenAI``, so
    it is accepted by ``ChatOpenAI`` and by every DeerFlow provider that subclasses
    it: ``PatchedChatOpenAI`` plus the self-hosted / reasoning adapters
    ``VllmChatModel``, ``MindIEChatModel``, ``PatchedChatDeepSeek``,
    ``PatchedChatMiMo``, ``PatchedChatStepFun`` and ``PatchedChatMiniMax``. We gate on
    ``issubclass(model_class, BaseChatOpenAI)`` rather than an explicit class-path
    allowlist so any OpenAI-compatible subclass inherits the default (and honors an
    explicit override) automatically. Issue #3189 was reported against ``mimo-v2.5``
    (``PatchedChatMiMo``); the original fix (#3195) matched only ``ChatOpenAI`` /
    ``PatchedChatOpenAI``, so those subclasses kept langchain-openai's aggressive
    built-in chunk-gap timeout and — worse — silently discarded a user's explicit
    ``stream_chunk_timeout``.

    Behaviour:

    * ``BaseChatOpenAI`` subclass: an explicit value in ``config.yaml`` is preserved.
      An explicit ``null`` is dropped upstream by ``model_dump(exclude_none=True)``
      and therefore treated as "unset", so the default is injected.
    * Any other client (e.g. ``ChatAnthropic``): drop the key so it is never
      forwarded to a constructor that does not declare it. The kwarg is not a
      declared field of these clients: depending on the client it is either
      silently dropped (``ChatAnthropic`` declares ``extra="ignore"``) or, for
      other OpenAI-style clients, diverted into ``model_kwargs`` and rejected
      at request time. Either way the user's intent is lost, so we drop it
      proactively instead.
    """
    if not issubclass(model_class, BaseChatOpenAI):
        model_settings_from_config.pop("stream_chunk_timeout", None)
        return
    if "stream_chunk_timeout" in model_settings_from_config:
        return
    model_settings_from_config["stream_chunk_timeout"] = _DEFAULT_STREAM_CHUNK_TIMEOUT_SECONDS


# gpt-6 家族在附载工具时必须使用 OpenAI 响应 API.
#
# 锁定的 ``langchain-openai==1.2.1`` 仍然通过
# ``/v1/chat/completions`` 使用经过的路由工具，用于其硬码 ``_RESPONSES_API_ONLY_PREFIXES``
# tuple (只使用gpt-5-pro样式名称)中未输入的每个
# 模型。 OpenAI 拒绝该端点上的gpt-6家族的功能工具("带有 reasoning_effort
# 的功能工具不支持gpt-6.<x> /v1/chat/completions "),
# 因此，一个配置为 ``langchain_openai:ChatOpenAI`` 的 gpt-6
# 模型加上任何工具都失败了。 每工具调用一个有 400. Newer langchain-openai
# (1.7.1+) 添加了一个 ``gpt-6 + tools`` – 响应
# API 分支。 后端的后端的输出， 这样被绑定的依赖性不会默默地打破整个 gpt-6 家族。
#
# 模型厂在任何工具被捆绑之前创建客户端，
# 因此此时无法表示"gpt-6+工具"
# 的检查——注射范围必然比上游捆绑时间
# 的路由要宽。 两个门保持了爆炸半径小:
#
# * ** 海关端口从未被接过。 ** ``_normalize_openai_base_url`` 仅在上
#   面跑出，因此一个与OpenAI兼容的网关/代用网关通过 ``base_url`` /
#   ``openai_api_base`` 已降落在 ``model_settings_from_config`` 中;
#   这些部署(LiteLLM, vLLM, 1-api,.)常常缺乏 ``/responses``,
#   而且不能默默地重新点出 ``AzureChatOpenAI``,也省略了:它分级
#   ``BaseChatOpenAI``,而Azure的答复 API 还需要
#   ``api-version >= 2025-04-01-preview``. A网关纯粹通过 ``OPENAI_BASE_URL``
#   / ``OPENAI_API_BASE`` 环境变量(开口)进行线接通。
#   SDK 's 回退',当"号"被通过时" ``base_url`` 也被当作一个自
#   定的终点。 已知的盲点: a ``BaseChatOpenAI`` 子类，它宣布自
#   己的 ``api_base`` 田地 ChatDeepSeek -tyle)跳过
#   ``_normalize_openai_base_url``,因此它的
#   ``api_base`` 从来没有变成 ``base_url``,并且是这个大门看不见的。
# * **注射被记录**,所以操作员可以追踪他们的模型为何在
#   诊断失败之前就开始呼叫 ``/responses``.
#
# Behaviour:
#
# * 明确 ``use_responses_api`` 总是取胜 true 或
#   false ——是操作者的路线决定，即使是在自定义终点或Azure上也是如此。
# * 否则，一个子类 ``BaseChatOpenAI``,其 ``model`` 起自 ``gpt-6`` 得到
#   ``use_responses_api: true`` + ``output_version: responses/v1``
#   注入，除非模型瞄准自定义终点 ``base_url`` / ``openai_api_base``,或
#   一组 ``OPENAI_BASE_URL`` / ``OPENAI_API_BASE`` env var)或是一种
#   ``AzureChatOpenAI``.
# * 仅一个明示 ``output_version`` (没有
#   ``use_responses_api`` )就意味着操作者期望回复格式
#   化:其值被保留并 ``use_responses_api: true``
#   仍然被注入，因此问题#6841)400s不会默默地再出现。
# * 其他任何模范家庭或客户 e.g. ChatAnthropic )都未受影响。
def _apply_openai_responses_api_default(model_class: type, model_settings_from_config: dict) -> None:
    if not issubclass(model_class, BaseChatOpenAI):
        return
    model_name = model_settings_from_config.get("model")
    if not isinstance(model_name, str) or not model_name.lower().startswith("gpt-6"):
        return
    # 明确的路由选择总是会取胜，即使在自定义终点或Azure上也是如此。
    if "use_responses_api" in model_settings_from_config:
        return
    # 自定义端点指运营商已经拥有的路由: OpenAI-兼容网关/代理(LiteLLM,
    # vLLM, 1-api)通过配置 base_url / openai_api_base
    # (上面的分类数字为 _normalize_openai_base_url)和阿苏尔
    # 部署，很少执行 /responses (Azure的额外需要api-version
    # QX2025-04-01-preview). 任由它们不受影响。 The Azure.
    # 检查走行 MRO, 也涵盖 env 配置 Azure 部署(
    # 模式设置中留下 azure_endpoint ) 和任何子类。
    if any(getattr(base, "__name__", "") == "AzureChatOpenAI" for base in model_class.__mro__):
        return
    if any(key in model_settings_from_config for key in ("base_url", "openai_api_base", "azure_endpoint")):
        return
    # A网关也可以通过环境纯接线:开口 SDK 回落到
    # OPENAI_BASE_URL / OPENAI_API_BASE,当
    # 通过无 base_url 时，所以在外接网关后再用gpt-6型
    # 号重接后接以 < 网关> /responses ——端口门存
    # 在确切的回归来避免。 将外接的入口像一个明确的终点一样对待。
    if os.getenv("OPENAI_BASE_URL") or os.getenv("OPENAI_API_BASE"):
        return
    if "output_version" in model_settings_from_config:
        # 操作员在不启用路由的情况下绑定输出版本—— 表示回复格式化。
        # 遵守该值但仍打开默认值， 否则 gpt-6 将保留在
        # /v1/chat/completions 上并重曝光 #6841。。
        model_settings_from_config["use_responses_api"] = True
        logger.debug(
            "gpt-6 model '%s': enabling OpenAI Responses API routing (use_responses_api=true) with operator output_version=%r",
            model_name,
            model_settings_from_config["output_version"],
        )
        return
    model_settings_from_config["use_responses_api"] = True
    model_settings_from_config["output_version"] = "responses/v1"
    logger.info(
        "gpt-6 model '%s': routing through the OpenAI Responses API (use_responses_api=true, output_version=responses/v1) because the pinned langchain-openai cannot call gpt-6 tools on /v1/chat/completions",
        model_name,
    )


def create_chat_model(name: str | None = None, thinking_enabled: bool = False, *, app_config: AppConfig | None = None, attach_tracing: bool = True, model_overrides: dict | None = None, **kwargs) -> BaseChatModel:
    """Create a chat model instance from the config.

    Args:
        name: The name of the model to create. If None, the first model in the config will be used.
        thinking_enabled: Enable the model's extended-thinking mode when supported.
        app_config: Explicit application config; falls back to the cached global if omitted.
        model_overrides: Optional per-caller sampling overrides (e.g. a custom
            agent's ``temperature`` / ``max_tokens``) layered on top of the
            model profile. ``None`` values are ignored so an unset override
            never clobbers a profile value. Applied before the thinking / Codex
            transforms so provider-specific normalization (e.g. Codex dropping
            ``max_tokens``) still governs an overridden value.
        attach_tracing: When True (default), attach tracing callbacks (Langfuse,
            LangSmith) directly to the model instance. Standalone callers — anything
            that invokes the model outside a LangGraph run that already wires tracing
            at the invocation root (``MemoryUpdater``, ad-hoc utilities, etc.) — keep
            this default so the model-level callback still produces traces. Callers
            that already attach tracing at the graph root (``make_lead_agent``, the
            in-graph ``TitleMiddleware``) MUST pass ``attach_tracing=False``; otherwise
            the same LLM call emits duplicate spans (one rooted at the graph, one at
            the model) and ``session_id`` / ``user_id`` metadata never reach the trace
            because the model becomes a nested observation whose ``langfuse_*`` keys
            get stripped.

    Returns:
        A chat model instance.
    """
    config = app_config or get_app_config()
    if name is None:
        name = config.models[0].name
    model_config = config.get_model_config(name)
    if model_config is None:
        raise ValueError(f"Model {name} not found in config") from None
    model_class = resolve_class(model_config.use, BaseChatModel)
    model_settings_from_config = model_config.model_dump(exclude_none=True, exclude=set(_MODEL_METADATA_FIELDS))
    if isinstance(model_config.reasoning, bool | str):
        # 在能力合同签订之前， ``reasoning`` 是无限制的
        # 提供方克瓦克 ChatOllama 使用布尔形式，对于gpt-os
        # 样式模型，则使用 ``low|medium|high``
        # 等分串。尽管合同元数据被排除在外，但继续沿遗留路径转发两者
        # above.
        model_settings_from_config["reasoning"] = model_config.reasoning
    # 层层/ 调用器采样覆盖 e.g。 配置图上有一个自定义智能体温度
    # / max_tokens。 忽略 None, 因此未设置的覆盖永
    # 远不会对配置图值进行拼接。 应用在这里 — — 在思维和代码转换
    # 到下面之前 — — 所以， 提供者特定的正常化( Codex
    # disapp max_tokens, 思维禁用路径) 仍然支配着合并
    # 价值与它是一个剖面图内在的。
    if model_overrides:
        model_settings_from_config.update({key: value for key, value in model_overrides.items() if value is not None})
    # 请求推理工作层相同。 常规的导引代理将键向前构建， 即使
    # 当 None (既非请求， 也不是习惯智能体 ) 时，
    # 它必须留下 kwargs: 也可以生成
    # reasoning_effort 的配置文件会将关键字两次交给构建者。
    # 代码验证和绘制下面请求的值本身。
    from deerflow.models.openai_codex_provider import CodexChatModel

    is_codex_model = issubclass(model_class, CodexChatModel)
    requested_reasoning_effort = kwargs.pop("reasoning_effort", None)
    # 计算有效 when_thinking_enabled,方法是在 `thinking` 快捷字段中合并。
    # `thinking` 快捷键相当于设置 when_thinking_enabled ["想"].
    has_thinking_settings = (model_config.when_thinking_enabled is not None) or (model_config.thinking is not None)
    effective_wte: dict = dict(model_config.when_thinking_enabled) if model_config.when_thinking_enabled else {}
    if model_config.thinking is not None:
        merged_thinking = {**(effective_wte.get("thinking") or {}), **model_config.thinking}
        effective_wte = {**effective_wte, "thinking": merged_thinking}

    # 每个征召者都有一个正常的推理政策(问题#
    # 5073:领先者智能体，子智能体，概括，产权产
    # 生和一发一发的公用事业，所以需要思考，无支
    # 持的思考和受限的努力词汇完全在一个地方执行。
    contract = resolve_reasoning_contract(model_config)
    # Codex的遗留/默认-路径适配器会写出通用的构造器密钥。
    # 已声明的自定义路径， 即使对于一个 Codex 子类， 也优先。
    codex_handles_generic_effort = is_codex_model and (contract.source == "legacy" or contract.effort is None or contract.effort.path == "reasoning_effort")
    if contract.source == "legacy" and thinking_enabled and has_thinking_settings and not contract.supports_thinking:
        raise ValueError(f"Model {name} does not support thinking. Set `supports_thinking` to true in the `config.yaml` to enable thinking.") from None
    try:
        resolved_reasoning = resolve_reasoning_request(contract, thinking_enabled=thinking_enabled, reasoning_effort=requested_reasoning_effort)
    except ReasoningPolicyError as exc:
        raise ValueError(f"Model {name}: {exc}") from exc
    if resolved_reasoning.adjustments:
        logger.info("Model '%s': reasoning request adjusted by its capability contract (%s)", name, ", ".join(resolved_reasoning.adjustments))
    requested_reasoning_effort = resolved_reasoning.reasoning_effort
    if contract.source == "legacy":
        # 没有 ``reasoning:`` 块的配置
        # 保存了由呼叫者生动思维旗所驱动的历史请求数据
        # 路径。与合同前工厂的唯一变化是其模板被深层地
        # (参见函数多克弦)所取代而不再取代整个设置。
        _apply_legacy_thinking_settings(
            model_settings_from_config,
            model_config,
            thinking_enabled=thinking_enabled,
            has_thinking_settings=has_thinking_settings,
            effective_wte=effective_wte,
            requested_reasoning_effort=requested_reasoning_effort,
            is_codex_model=is_codex_model,
        )
        if not contract.supports_reasoning_effort:
            requested_reasoning_effort = None
            model_settings_from_config.pop("reasoning_effort", None)
    else:
        thinking_enabled = resolved_reasoning.thinking_enabled
        _apply_contract_thinking_settings(
            model_settings_from_config,
            contract,
            model_config,
            thinking_enabled=thinking_enabled,
            effective_wte=effective_wte,
            requested_reasoning_effort=requested_reasoning_effort,
            codex_handles_generic_effort=codex_handles_generic_effort,
        )

    # 将 api_base -> base_url 同名词 FIRST 正常化，因此下游OpenAI相容的heuritics
    # stream_usage 默认值下/ stream_chunk_timeout 参见"犬形"终点键。
    _normalize_openai_base_url(model_class, model_settings_from_config)
    _apply_stream_chunk_timeout_default(model_class, model_settings_from_config)
    # gpt-6 + 工具必须通过resinance API 进行路由(参见帮助docstring).
    _apply_openai_responses_api_default(model_class, model_settings_from_config)

    # 对于 Codex 响应 API 模型: 地图思维模式到 reasoning_effort
    if is_codex_model:
        # ChatGPT代码的终点目前拒绝 max_tokens / max_output_tokens.
        model_settings_from_config.pop("max_tokens", None)

        if codex_handles_generic_effort:
            # 如果提供(低/中/高),则使用前端的明示 reasoning_effort
            if not thinking_enabled:
                model_settings_from_config["reasoning_effort"] = "none"
            elif requested_reasoning_effort in ("low", "medium", "high", "xhigh"):
                model_settings_from_config["reasoning_effort"] = requested_reasoning_effort
            elif "reasoning_effort" not in model_settings_from_config:
                model_settings_from_config["reasoning_effort"] = "medium"

    # 对于MindIE模型:执行保守的重试默认。
    # 超时正常化由MindieChatModel本身处理。
    if getattr(model_class, "__name__", "") == "MindIEChatModel":
        # 强制实施 max_retries 限制，防止出现相伴而行的超时。
        model_settings_from_config["max_retries"] = model_settings_from_config.get("max_retries", 1)

    # 保证 stream_usage 启用以启用符号使用元数据可在流回式回复中找
    # 到。 LangChain's BaseChatOpenAI 仅默认
    # stream_usage=True 当没有习惯时 base_url/api_base
    # 设定，所以模型击中第三方端点(e.g. doubao, deepseek)
    # 默默地丢失了使用数据。我们默认它为 True 除非有明确的配置。
    if "stream_usage" not in model_settings_from_config and "stream_usage" not in kwargs:
        if "stream_usage" in getattr(model_class, "model_fields", {}):
            model_settings_from_config["stream_usage"] = True

    # 将所申报的上下文窗口翻译为Langchain剖面图依赖性特征 e.g.
    # SummarizationMiddleware 分点触发器，从剖面图
    # 解决阈值[" max_input_tokens ] " 为第三方
    # OpenAI兼容模型工作，其 SDK 船舶没有自己的剖面图#3103.
    # ``profile`` 是一个只元数据 BaseChatModel 字段。
    # (不包括) = True, 并且从未达到提供方请求请求数据。
    # 呼叫者或 model_overrides 的清晰描述从未被打乱。
    translate_context_window = bool(model_config.context_window) and "profile" not in kwargs and "profile" not in model_settings_from_config

    if model_config.request_admission is not None:
        from deerflow.models.request_admission import get_request_admission

        if "rate_limiter" in kwargs or "rate_limiter" in model_settings_from_config:
            raise ValueError("request_admission cannot be combined with a custom rate_limiter")
        model_settings_from_config["rate_limiter"] = get_request_admission(name, model_config.request_admission)
        # SDK- 内部复试不复入 BaseChatModel入会钩。
        # 继续重试在中间软件层，每一次尝试都以速度进行。
        if "max_retries" in model_class.model_fields:
            kwargs.pop("max_retries", None)
            model_settings_from_config["max_retries"] = 0

    _warn_unknown_model_settings(model_class, name, model_settings_from_config)

    # 配置提供默认值，调用方显式传入的非空参数统一覆盖配置。
    # 先合并再展开，避免同名字段通过两个 **dict 传入时触发 TypeError。
    effective_model_settings = dict(model_settings_from_config)
    effective_model_settings.update({key: value for key, value in kwargs.items() if value is not None})
    model_instance = model_class(**effective_model_settings)

    if translate_context_window:
        # * 工程后合并为提供方'被推断的剖面:通过 ``profile``
        # 给建筑师的 REPLACE 整个推断元数据 (
        # tool_calling, structured_output,
        # io容量， 输出限制) 仅此一键。 已宣布窗口获胜
        # max_input_tokens 操作员之所以设置它，正是因为
        # 推断(或缺失)值与其网关不符。
        inferred_profile = getattr(model_instance, "profile", None)
        model_instance.profile = {**(inferred_profile or {}), "max_input_tokens": model_config.context_window}

    if attach_tracing:
        callbacks = build_tracing_callbacks()
        if callbacks:
            existing_callbacks = model_instance.callbacks or []
            model_instance.callbacks = [*existing_callbacks, *callbacks]
            logger.debug(f"Tracing attached to model '{name}' with providers={len(callbacks)}")
    return model_instance
