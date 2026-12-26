"""同一组断言可选用 Chromium 访问回环网关，验证真实 HTTP 而不改动生产认证。"""

import asyncio
import json
import os
import secrets
import socket
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import uvicorn
from starlette.responses import HTMLResponse, Response


class BrowserClient:
    def __init__(self, process):
        self.process = process

    async def request(self, method, path, **kwargs):
        line = json.dumps(dict(method=method, path=path, headers=kwargs.get("headers", {}), body=kwargs.get("json"))).encode() + b"\n"
        self.process.stdin.write(line)
        await self.process.stdin.drain()
        reply = await asyncio.wait_for(self.process.stdout.readline(), timeout=40)
        assert reply, "未收到浏览器响应"
        item = json.loads(reply)
        return httpx.Response(item["status"], headers=item["headers"], content=item["body"].encode())

    async def get(self, path, **kwargs):
        return await self.request("GET", path, **kwargs)

    async def put(self, path, **kwargs):
        return await self.request("PUT", path, **kwargs)

    async def post(self, path, **kwargs):
        return await self.request("POST", path, **kwargs)


@asynccontextmanager
async def client_for(app):
    if os.getenv("SC_REVIEW_BROWSER") != "1":
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            yield client
        return
    key = secrets.token_hex(24)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        host = "127.0.0.1:" + str(sock.getsockname()[1])

        async def isolated(scope, receive, send):
            # 只接受本次测试进程的随机凭据，不开放无认证的本地测试接口。
            headers = dict(scope.get("headers", []))
            if headers.get(b"host") != host.encode() or headers.get(b"x-test-instance") != key.encode():
                return await Response(status_code=403)(scope, receive, send)
            if scope["path"] == "/":
                return await HTMLResponse("<html lang='zh'><title>隔离验收</title></html>")(scope, receive, send)
            await app(scope, receive, send)

        server = uvicorn.Server(uvicorn.Config(isolated, lifespan="off", access_log=False, log_level="error", ws="none"))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        proc = None
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if task.done():
                        await task
                    await asyncio.sleep(0.01)
            proc = await asyncio.create_subprocess_exec(
                "node",
                "scripts/review-browser.mjs",
                cwd=Path(__file__).resolve().parents[2] / "frontend",
                env={**os.environ, "SC_INSTANCE_KEY": key, "SC_REVIEW_HOST": host},
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                limit=16 * 1024 * 1024,
            )
            yield BrowserClient(proc)
        finally:
            if proc and proc.returncode is None:
                proc.stdin.close()
                try:
                    await asyncio.wait_for(proc.wait(), 10)
                except TimeoutError:
                    proc.kill()
                    await proc.wait()
            server.should_exit = True
            await task
