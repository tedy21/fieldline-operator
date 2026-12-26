"""Settings from the environment. A value that cannot be read is an error, never a default."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

from fieldline_operator.gateway.gateway import (
    DEFAULT_BUDGET_USD,
    GatewayConfig,
    ModelPrice,
)
from fieldline_operator.policy.model import EVERY_REPLY, UNCLEAR_ONLY

AGENTS = ("qualification", "product", "conversation")
CONFIRMED, QUOTED = "confirmed", "quoted"
MODEL_TASKS = ("read", "qualify")
OPENROUTER_URL = "https://openrouter.ai/api/v1"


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
    relay_key: str | None = field(default=None, repr=False)
    relay_record: Path | None = None
    repo_url: str | None = None
    factory: str = "simulated"
    factory_url: str = ""
    factory_secret: str = field(default="", repr=False)
    factory_world_file: Path | None = None
    gateway: GatewayConfig = field(default_factory=GatewayConfig)
    reply_review: str = EVERY_REPLY
    restrictions_copy: Path | None = None
    model_url: str = OPENROUTER_URL
    model_key: str = field(default="", repr=False)
    # What a model may do. The rules do the rest, so texts and solutions never come from a model.
    model_tasks: tuple[str, ...] | None = None
    # confirmed = our patterns must know the wording too. quoted = whole quoted sentences do.
    model_verdicts: str = CONFIRMED
    weekly_usd: Decimal = Decimal(0)
    call_max_usd: Decimal = Decimal("0.01")
    spend_file: Path | None = None
    # In market mode. Without this no public post is proposed or sent, whoever approves it.
    public_posts: bool = False

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "Settings":
        mode = env.get("FIELDLINE_MODE") or "sim"
        map_file = env.get("FIELDLINE_SIMHOURS_MAP")
        if mode not in ("sim", "simhours", "market"):
            raise ConfigError(f"FIELDLINE_MODE={mode} is not known: use sim, simhours or market")
        if mode == "simhours" and not map_file:
            raise ConfigError(
                "FIELDLINE_MODE=simhours needs FIELDLINE_SIMHOURS_MAP: contract v1 does not name "
                "the world's tools, so a file has to"
            )
        enabled = (env.get("FIELDLINE_MODELS_ENABLED") or "false").lower()
        if enabled not in ("true", "false"):
            raise ConfigError("FIELDLINE_MODELS_ENABLED must be true or false")
        posts = (env.get("FIELDLINE_PUBLIC_POSTS") or "false").lower()
        if posts not in ("true", "false"):
            raise ConfigError("FIELDLINE_PUBLIC_POSTS must be true or false")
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
        review = env.get("FIELDLINE_REPLY_REVIEW") or EVERY_REPLY
        if review not in (EVERY_REPLY, UNCLEAR_ONLY):
            raise ConfigError(
                f"FIELDLINE_REPLY_REVIEW={review} is not known: use every_reply or unclear_only"
            )
        copy = env.get("FIELDLINE_RESTRICTIONS_COPY")
        record = env.get("FIELDLINE_RELAY_RECORD")
        spend = env.get("FIELDLINE_MODEL_SPEND_FILE")
        verdicts = env.get("FIELDLINE_MODEL_VERDICTS") or CONFIRMED
        if verdicts not in (CONFIRMED, QUOTED):
            raise ConfigError("FIELDLINE_MODEL_VERDICTS must be confirmed or quoted")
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
            relay_key=env.get("SIMHOURS_RELAY_KEY") or None,
            relay_record=Path(record) if record else None,
            repo_url=env.get("FIELDLINE_REPO_URL") or None,
            factory=factory,
            factory_url=env.get("VDH_FRONTDOOR_URL") or "",
            factory_secret=env.get("VDH_WEBHOOK_SECRET") or "",
            factory_world_file=Path(world_file) if world_file else None,
            gateway=_gateway(env, enabled=enabled == "true", budget=budget),
            model_url=env.get("OPENROUTER_BASE_URL") or OPENROUTER_URL,
            model_key=env.get("OPENROUTER_API_KEY") or "",
            model_tasks=MODEL_TASKS,
            model_verdicts=verdicts,
            weekly_usd=_usd(env, "FIELDLINE_MODEL_WEEKLY_USD", "0"),
            call_max_usd=_usd(env, "FIELDLINE_MODEL_CALL_USD", "0.01"),
            spend_file=Path(spend) if spend else None,
            public_posts=posts == "true",
            reply_review=review,
            restrictions_copy=Path(copy) if copy else None,
        )


def _usd(env: Mapping[str, str], name: str, default: str) -> Decimal:
    try:
        value = Decimal(env.get(name) or default)
    except InvalidOperation as exc:
        raise ConfigError(f"{name} is not a number") from exc
    if not value.is_finite() or value < 0:
        raise ConfigError(f"{name} must be zero or more")
    return value


def _gateway(env: Mapping[str, str], *, enabled: bool, budget: Decimal) -> GatewayConfig:
    """One model for all three specialists. Without its price it is not used: see the gateway."""
    model, price = env.get("FIELDLINE_MODEL"), env.get("FIELDLINE_MODEL_PRICE")
    if enabled and not (model and price and env.get("OPENROUTER_API_KEY")):
        raise ConfigError(
            "FIELDLINE_MODELS_ENABLED=true needs FIELDLINE_MODEL, FIELDLINE_MODEL_PRICE and "
            "OPENROUTER_API_KEY"
        )
    if not model or not price:
        return GatewayConfig(enabled=enabled, budget_usd=budget, finish_reason_required=True)
    try:
        paid_in, paid_out = (Decimal(part) for part in price.split("/"))
        known = ModelPrice(paid_in, paid_out)
        if not (paid_in.is_finite() and paid_out.is_finite()) or paid_in + paid_out == 0:
            raise ValueError
    except (InvalidOperation, ValueError):
        raise ConfigError(
            "FIELDLINE_MODEL_PRICE must be USD per million tokens, input/output, as in 0.10/0.50"
        ) from None
    return GatewayConfig(
        enabled=enabled,
        budget_usd=budget,
        models=dict.fromkeys(AGENTS, model),
        prices={model: known},
        finish_reason_required=True,
    )


def _seconds(env: Mapping[str, str], name: str, default: str) -> float:
    try:
        value = float(env.get(name) or default)
    except ValueError as exc:
        raise ConfigError(f"{name} is not a number") from exc
    if not 0.05 <= value <= 3600:
        raise ConfigError(f"{name} must be between 0.05 and 3600 seconds")
    return value
