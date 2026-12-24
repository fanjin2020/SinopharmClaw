import pytest
from langchain_core.tools import StructuredTool
from langchain_core.tools import tool as as_tool

from sinopharm.tools.builtins.tool_search import MAX_RESULTS, DeferredToolCatalog


@as_tool
def alpha_search(query: str) -> str:
    "Search alpha records by query."
    return query


@as_tool
def beta_translate(text: str) -> str:
    "Translate beta text."
    return text


@pytest.fixture
def catalog() -> DeferredToolCatalog:
    return DeferredToolCatalog((alpha_search, beta_translate))


def test_names(catalog):
    assert catalog.names == frozenset({"alpha_search", "beta_translate"})


def test_search_select(catalog):
    got = catalog.search("select:alpha_search")
    assert [t.name for t in got] == ["alpha_search"]


def _make_tool(name: str):
    @as_tool(name)
    def _t(query: str) -> str:
        "A searchable deferred tool."
        return query

    return _t


@pytest.fixture
def wide_catalog() -> DeferredToolCatalog:
    """More tools than ``MAX_RESULTS`` so the cap boundary is reachable."""
    return DeferredToolCatalog(tuple(_make_tool(f"tool_{c}") for c in "abcdefgh"))


def test_search_select_returns_all_requested(wide_catalog):
    """``select:`` returns every named tool without capping.

    Mirrors ``test_skill_catalog.py::test_select_returns_all_requested``. The
    two catalogs share the same query grammar and the same ``MAX_RESULTS = 5``;
    ``select:`` names its targets explicitly, so capping it silently drops
    schemas the model asked for by name -- and picks the survivors by catalog
    order, not request order.
    """
    wanted = [f"tool_{c}" for c in "abcdef"]  # 6 > MAX_RESULTS
    got = [t.name for t in wide_catalog.search("select:" + ",".join(wanted))]

    assert got == wanted


@pytest.mark.parametrize("query", ["+tool_", "searchable"])
def test_search_ranked_modes_stay_capped(wide_catalog, query):
    """Only ``select:`` is uncapped; the ranked modes keep their ``MAX_RESULTS`` cap.

    Guards the fix from being widened into the branches whose docstring does
    promise "up to max_results best matches".
    """
    got = wide_catalog.search(query)

    assert len(got) == MAX_RESULTS


def test_search_plus_keyword(catalog):
    got = catalog.search("+beta translate")
    assert [t.name for t in got] == ["beta_translate"]


def test_search_regex_on_description(catalog):
    got = catalog.search("translate")
    assert "beta_translate" in [t.name for t in got]


def test_search_invalid_regex_falls_back_to_literal():
    @as_tool
    def calc(expr: str) -> str:
        "Compute sum(a, b) style expressions."
        return expr

    cat = DeferredToolCatalog((calc, alpha_search))
    # "sum (")"是无效的 regex (unaquality paren). 搜索
    # () 绝不能提高。 它会回到字面匹配， 在描述中找到 calc 的"sum (").
    assert [t.name for t in cat.search("sum(")] == ["calc"]
    # 无相之文是定相取空(而仍不得起起也。
    assert cat.search("zzz(") == []


def test_search_empty_query_returns_empty(catalog):
    # 空/ 空白只查询是毫无意义的。 与其让空正则ex匹配每
    # 个工具， 搜索() 返回不为任何， 模型会得到一个清
    # 晰的"无匹配" 信号并重排， 而不是在噪音上进行操作。
    assert catalog.search("") == []
    assert catalog.search("   ") == []


def test_search_bare_plus_returns_empty(catalog):
    # 一个没有必需的符号的"+"前缀是模式输入错误的，它必须返回
    # 不匹配，而不是在 [0] 部分上加高 IndexError.
    # " +"条到"+",所以它也在这里行走，必须同样处理。
    assert catalog.search("+") == []
    assert catalog.search(" + ") == []
    assert catalog.search("+   ") == []


def test_hash_stable_across_instances():
    c1 = DeferredToolCatalog((alpha_search, beta_translate))
    c2 = DeferredToolCatalog((beta_translate, alpha_search))
    assert c1.hash == c2.hash


def test_hash_changes_with_membership():
    c1 = DeferredToolCatalog((alpha_search, beta_translate))
    c2 = DeferredToolCatalog((alpha_search,))
    assert c1.hash != c2.hash


def test_search_select_not_capped_at_max_results():
    """select: must return ALL requested tools, even when >MAX_RESULTS."""
    tools = tuple(StructuredTool.from_function(func=lambda q="": q, name=f"tool_{i:02d}", description=f"Tool {i}") for i in range(8))
    cat = DeferredToolCatalog(tools)
    names_csv = ",".join(f"tool_{i:02d}" for i in range(8))
    got = cat.search(f"select:{names_csv}")
    assert len(got) == 8
    assert [t.name for t in got] == [f"tool_{i:02d}" for i in range(8)]
