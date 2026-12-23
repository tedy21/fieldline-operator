"""Settings from the environment. A value that cannot be read is an error, never a default."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

from fieldline_operator.gateway.gateway import DEFAULT_BUDGET_USD, GatewayConfig


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Settings:
    home: Path
    registry_dir: Path
    log_level: str = "INFO"
    gateway: GatewayConfig = field(default_factory=GatewayConfig)

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "Settings":
        if (mode := env.get("FIELDLINE_MODE") or "sim") != "sim":
            raise ConfigError(f"FIELDLINE_MODE={mode} is not available: only sim is built")
        enabled = (env.get("FIELDLINE_MODELS_ENABLED") or "false").lower()
        if enabled not in ("true", "false"):
            raise ConfigError("FIELDLINE_MODELS_ENABLED must be true or false")
        try:
            budget = Decimal(env.get("FIELDLINE_BUDGET_USD") or DEFAULT_BUDGET_USD)
        except InvalidOperation as exc:
            raise ConfigError("FIELDLINE_BUDGET_USD is not a number") from exc
        if not budget.is_finite() or budget < 0:
            raise ConfigError("FIELDLINE_BUDGET_USD must be zero or more")
        level = (env.get("FIELDLINE_LOG_LEVEL") or "INFO").upper()
        if level not in ("DEBUG", "INFO", "WARNING", "ERROR"):
            raise ConfigError("FIELDLINE_LOG_LEVEL is not a log level")
        return cls(
            home=Path(env.get("FIELDLINE_HOME") or "./var"),
            registry_dir=Path(env.get("FIELDLINE_REGISTRY") or "./registry"),
            log_level=level,
            gateway=GatewayConfig(enabled=enabled == "true", budget_usd=budget),
        )
