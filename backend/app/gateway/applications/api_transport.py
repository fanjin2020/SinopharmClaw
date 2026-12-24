"""企业接口使用已获部署许可的固定 HTTPS 源。"""

import asyncio
import os
from urllib.parse import urlsplit

import httpx

from app.data_targets import normalize_host
from app.gateway.applications.targets import check_target, deployment_allows, resolve_data_addresses
from sinopharm.mcp.personal_network import personal_httpx_client_factory


class _ApplicationTransport(httpx.AsyncBaseTransport):
    """连接已核验的地址，保留业务主机名用于证书和 HTTP 校验。"""

    def __init__(self, host, port):
        self.host = host
        self.port = port
        context = httpx.create_ssl_context(trust_env=False)
        if pem := os.getenv("SC_INTERNAL_API_CA_FILE", "").strip():
            context.load_verify_locations(cafile=pem)
        self._transport = httpx.AsyncHTTPTransport(verify=context, trust_env=False)

    async def handle_async_request(self, request):
        url = request.url
        if url.scheme != "https" or url.userinfo or normalize_host(url.host) != self.host or (url.port or 443) != self.port:
            raise ValueError("接口请求超出已批准的 HTTPS 源")
        async with asyncio.timeout(7):
            addresses = await asyncio.to_thread(resolve_data_addresses, self.host)
        for index, address in enumerate(addresses):
            # 原请求的 Host 来自固定来源。TCP 用核验后的地址，TLS 用原服务名。
            pinned = httpx.Request(
                request.method,
                url.copy_with(host=address),
                headers=request.headers,
                stream=request.stream,
                extensions={**request.extensions, "sni_hostname": url.raw_host.decode("ascii")},
            )
            try:
                return await self._transport.handle_async_request(pinned)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                if index + 1 == len(addresses):
                    raise
        raise AssertionError("地址核验未返回候选")

    async def aclose(self):
        await self._transport.aclose()


def client_for(row, *, headers):
    cfg = row["config"]
    aid = row["app_id"]
    check_target(aid, cfg)
    internal_ids = {item.strip() for item in os.getenv("SC_ROUTER_INTERNAL_API_IDS", "").split(",") if item.strip()}
    if row["kind"] != "api" or row.get("id") not in internal_ids:
        return personal_httpx_client_factory(headers=headers, timeout=7)

    url = urlsplit(cfg["url"])
    host, port = normalize_host(url.hostname), url.port or 443
    # 开发环境快捷开关也不能授予内网接入资格，后台只保存来源，不扩大部署清单。
    if not deployment_allows(aid, host, port):
        raise ValueError("该企业接口未列入部署批准的 HTTPS 地址")
    return httpx.AsyncClient(headers=headers, timeout=7, follow_redirects=False, trust_env=False, transport=_ApplicationTransport(host, port))
