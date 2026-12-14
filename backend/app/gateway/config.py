import os

from pydantic import BaseModel, Field

from app.gateway.auth_disabled import is_explicit_production_environment


class GatewayConfig(BaseModel):
    """Configuration for the API Gateway."""

    host: str = Field(default="0.0.0.0", description="Host to bind the gateway server")
    port: int = Field(default=8001, description="Port to bind the gateway server")
    enable_docs: bool = Field(default=True, description="Enable Swagger/ReDoc/OpenAPI endpoints")


_gateway_config: GatewayConfig | None = None


def get_gateway_config() -> GatewayConfig:
    """Get gateway config, loading from environment if available."""
    global _gateway_config
    if _gateway_config is None:
        _gateway_config = GatewayConfig(
            # 容器可能传入空端口，此时使用网关默认端口。
            host=os.getenv("GATEWAY_HOST") or "0.0.0.0",
            port=int(os.getenv("GATEWAY_PORT") or "8001"),
            enable_docs=os.getenv("GATEWAY_ENABLE_DOCS", "false" if is_explicit_production_environment() else "true").lower() == "true",
        )
    return _gateway_config
