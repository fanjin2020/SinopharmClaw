"""统一处理包含密码、密钥等凭据的请求校验错误。"""

from fastapi import HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute


class SensitiveInputRoute(APIRoute):
    """保留接口原有的错误提示，禁止将原始字段值或请求体返回给客户端。"""

    validation_detail: str | dict[str, str] | None = None

    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request: Request):
            try:
                return await original(request)
            except RequestValidationError as exc:
                # 模型级校验的 input 可能包含整份配置。只保留表单定位错误所需的字段。
                detail = self.validation_detail or [{key: item[key] for key in ("type", "loc", "msg")} for item in exc.errors()]
                raise HTTPException(422, detail=detail) from None

        return handler
