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
    tick_s: float = 1.0
    heartbeat_s: float = 30.0
    clock_file: Path | None = None
    mode: str = "sim"
    map_file: Path | None = None
    endpoint_secret: str | None = field(default=None, repr=False)
    repo_url: str | None = None
    factory: str = "simulated"
    factory_url: str = ""
    factory_secret: str = field(default="", repr=False)
    factory_world_file: Path | None = None
    gateway: GatewayConfig = field(default_factory=GatewayConfig)

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "Settings":
        mode = env.get("FIELDLINE_MODE") or "sim"
        map_file = env.get("FIELDLINE_SIMHOURS_MAP")
        if mode not in ("sim", "simhours"):
            raise ConfigError(f"FIELDLINE_MODE={mode} is not known: use sim or simhours")
        if mode == "simhours" and not map_file:
            raise ConfigError(
                "FIELDLINE_MODE=simhours needs FIELDLINE_SIMHOURS_MAP: contract v1 does not name "
                "the world's tools, so a file has to"
            )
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
        clock_file = env.get("FIELDLINE_CLOCK_FILE")
        factory = env.get("FIELDLINE_FACTORY") or "simulated"
        if factory not in ("simulated", "vdh"):
            raise ConfigError(f"FIELDLINE_FACTORY={factory} is not known: use simulated or vdh")
        needed = ("VDH_FRONTDOOR_URL", "VDH_WEBHOOK_SECRET", "VDH_WORLD_FILE")
        missing = [name for name in needed if not env.get(name)]
        if factory == "vdh" and missing:
            raise ConfigError(f"FIELDLINE_FACTORY=vdh needs {', '.join(missing)}")
        world_file = env.get("VDH_WORLD_FILE")
        return cls(
            home=Path(env.get("FIELDLINE_HOME") or "./var"),
            registry_dir=Path(env.get("FIELDLINE_REGISTRY") or "./registry"),
            log_level=level,
            tick_s=_seconds(env, "FIELDLINE_TICK_S", "1"),
            heartbeat_s=_seconds(env, "FIELDLINE_HEARTBEAT_S", "30"),
            clock_file=Path(clock_file) if clock_file else None,
            mode=mode,
            map_file=Path(map_file) if map_file else None,
            endpoint_secret=env.get("SIMHOURS_OPERATOR_SECRET") or None,
            repo_url=env.get("FIELDLINE_REPO_URL") or None,
            factory=factory,
            factory_url=env.get("VDH_FRONTDOOR_URL") or "",
            factory_secret=env.get("VDH_WEBHOOK_SECRET") or "",
            factory_world_file=Path(world_file) if world_file else None,
            gateway=GatewayConfig(enabled=enabled == "true", budget_usd=budget),
        )


def _seconds(env: Mapping[str, str], name: str, default: str) -> float:
    try:
        value = float(env.get(name) or default)
    except ValueError as exc:
        raise ConfigError(f"{name} is not a number") from exc
    if not 0.05 <= value <= 3600:
        raise ConfigError(f"{name} must be between 0.05 and 3600 seconds")
    return value
