"""What still stands between this machine and a real run. It reads, and changes nothing.

It must not create the database: the registry files become version 1 on the first start of a home,
and an owner who only wanted to look would have frozen decisions that they had not made yet.
"""

import sqlite3
from collections.abc import Iterator, Mapping
from enum import StrEnum

import yaml

from fieldline_operator.adapters.simhours.mapping import MappingError, load_map
from fieldline_operator.adapters.simhours.relay import check_key
from fieldline_operator.adapters.vdh_factory_v1.client import FactoryHttpClient, load_world
from fieldline_operator.adapters.wire import load_webhook
from fieldline_operator.common import SystemClock
from fieldline_operator.config import ConfigError, Settings
from fieldline_operator.persistence import runs as run_store
from fieldline_operator.persistence.db import Database
from fieldline_operator.policy.kill_switch import KillSwitch
from fieldline_operator.registry.catalog import Catalog, RegistryError, load_catalog
from fieldline_operator.registry.service import RegistryService

INVENTED = "mock_"  # tool names in tests/fixtures/world-contract.yaml


class Level(StrEnum):
    BLOCKS = "BLOCKS"  # do not start
    LIMITS = "LIMITS"  # it runs, but something will wait or be refused
    CHECK = "CHECK"  # only a person can tell
    OK = "ok"


Finding = tuple[Level, str]


def inspect(env: Mapping[str, str]) -> Iterator[Finding]:
    try:
        settings = Settings.from_env(env)
    except ConfigError as exc:
        yield Level.BLOCKS, str(exc)
        return
    yield from _connection(settings)
    yield from _home(settings)


def _connection(settings: Settings) -> Iterator[Finding]:
    if settings.mode == "simhours":
        yield Level.OK, "mode simhours: messages go to the world"
    elif settings.mode == "market":
        yield Level.OK, "mode market: the operator works with the tools of the market itself"
    else:
        yield Level.BLOCKS, "FIELDLINE_MODE is sim: messages would only go to a local file"
    if settings.map_file:
        try:
            mapping = load_map(settings.map_file)
        except MappingError as exc:
            yield Level.BLOCKS, str(exc)
        else:
            tools = [t.tool for t in (mapping.send_message, mapping.find_message) if t]
            if mapping.send_message is None:
                yield Level.BLOCKS, "the map names no tool that sends a message"
            elif any(tool.startswith(INVENTED) for tool in tools):
                yield Level.BLOCKS, "the map still has the invented tool names of our tests"
            else:
                yield Level.CHECK, f"tools taken from the map, not compared: {', '.join(tools)}"
            if mapping.find_message is None:
                yield Level.LIMITS, "no lookup tool: each uncertain send waits for you"
    yield from _transport(settings)
    yield from _factory(settings)
    if settings.clock_file:
        yield Level.BLOCKS, "FIELDLINE_CLOCK_FILE is set: real tokens and signatures need real time"
    if settings.gateway.enabled:
        yield Level.LIMITS, "models are enabled: each answer costs money, up to the budget"


def _transport(settings: Settings) -> Iterator[Finding]:
    """Either way in is enough. A key or secret with the wrong form is wrong in both cases."""
    if settings.relay_key:
        try:
            check_key(settings.relay_key)
            yield Level.CHECK, "the relay key has the right form: start with `serve-relay`"
        except ValueError as exc:
            yield Level.BLOCKS, f"SIMHOURS_RELAY_KEY: {exc}"
    if settings.endpoint_secret or not settings.relay_key:
        try:
            load_webhook(settings.endpoint_secret or "")
            yield Level.OK, "the endpoint secret has the right form"
        except ValueError as exc:
            yield Level.BLOCKS, f"SIMHOURS_OPERATOR_SECRET: {exc}"


def _factory(settings: Settings) -> Iterator[Finding]:
    if settings.factory != "vdh" or settings.factory_world_file is None:
        yield Level.LIMITS, "no factory is connected: pilot orders are refused or only simulated"
        return
    try:
        FactoryHttpClient(settings.factory_url, settings.factory_secret, lambda: True)
        load_world(settings.factory_world_file)
        yield Level.CHECK, f"each approved pilot is really ordered at {settings.factory_url}"
    except ConfigError as exc:
        yield Level.BLOCKS, str(exc)


def _home(settings: Settings) -> Iterator[Finding]:
    database = Database(settings.home / "operator.db")
    try:
        if not database.path.exists():
            yield Level.OK, f"{settings.home} is fresh: the registry files apply at the first start"
            if (settings.home / "KILL").exists():
                yield Level.BLOCKS, "a KILL file is in the home folder"
            yield from _decisions(load_catalog(settings.registry_dir))
            return
        clock = SystemClock()
        registry = RegistryService(settings.registry_dir, clock)
        with database.read() as conn:
            yield Level.CHECK, f"{settings.home} was used before: its contacts and opt-outs stay"
            if KillSwitch(settings.home, clock).is_stopped(conn):
                yield Level.BLOCKS, "the operator is stopped: see `fieldline resume`"
            if run := run_store.open_run(conn):
                yield Level.CHECK, f"run {run.session_id} is open: no other can start until it ends"
            if changed := registry.seed_differences(conn):
                names = ", ".join(entry["id"] for _, entry in changed)
                yield Level.LIMITS, f"edited files that are not in force here: {names}"
            yield from _decisions(registry.catalog(conn))
    except (RegistryError, OSError, yaml.YAMLError) as exc:
        yield Level.BLOCKS, f"the registry cannot be used: {exc}"
    except sqlite3.Error as exc:
        yield Level.BLOCKS, f"{database.path} cannot be read: {exc}"


def _decisions(catalog: Catalog) -> Iterator[Finding]:
    """The owner's part, from the entries that would be in force."""
    suffixes = ", ".join(catalog.recipient_suffixes())
    yield Level.CHECK, f"only addresses that end in {suffixes} can get a message"
    priced = [p for p in catalog.all("price") if p["approval_status"] == "approved"]
    for price in priced:
        yield (
            Level.CHECK,
            f"{price['id']}: {price['amount']} {price['currency']}, usable once the simulated date "
            f"is {price['effective_date']} or later",
        )
    if not any(p["unit"] in ("pilot", "setup") for p in priced):
        yield Level.LIMITS, "no approved pilot price: no pilot can be offered"
    for kind, effect in (
        ("template", "each message that uses one waits for you"),
        ("product", "each message that shows one waits for you"),
        ("claim", "these are never used"),
    ):
        entries = catalog.all(kind)
        waiting = [e["id"] for e in entries if e["approval_status"] != "approved"]
        if waiting:
            count = f"{len(waiting)} of {len(entries)} {kind}s not approved"
            yield Level.LIMITS, f"{count}, {effect}: {', '.join(waiting)}"
        else:
            yield Level.OK, f"all {kind}s approved"
    if catalog.all("owner")[0]["goal"]["target"] is None:
        yield Level.LIMITS, "the goal has no target: nobody can say if it was reached"


def report(env: Mapping[str, str]) -> int:
    """1 if something blocks. 0 never means that Sim Hours will accept us."""
    found = list(inspect(env))
    for level in Level:
        for mine, text in found:
            if mine is level:
                print(f"{level:<7} {text}")
    blocked = any(level is Level.BLOCKS for level, _ in found)
    print("\nNot ready." if blocked else "\nNothing here blocks a start. Sim Hours was not asked.")
    return int(blocked)
