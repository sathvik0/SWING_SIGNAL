"""Auto-discovers every Strategy subclass in backend/strategies/*.py."""

from __future__ import annotations

import importlib
import inspect
import pkgutil
from typing import Any

import backend.strategies as pkg
from backend.strategies.base import Strategy

_SKIP = {"base", "registry", "filters", "runner", "common", "fno_base"}


def strategy_classes() -> dict[str, type[Strategy]]:
    found: dict[str, type[Strategy]] = {}
    for mod in pkgutil.iter_modules(pkg.__path__):
        if mod.name in _SKIP or mod.name.startswith("_"):
            continue
        module = importlib.import_module(f"{pkg.__name__}.{mod.name}")
        for _, obj in inspect.getmembers(module, inspect.isclass):
            if issubclass(obj, Strategy) and obj is not Strategy and not inspect.isabstract(obj):
                if obj.key in found and found[obj.key] is not obj:
                    raise ValueError(f"duplicate strategy key {obj.key!r}")
                found[obj.key] = obj
    return dict(sorted(found.items(), key=lambda kv: kv[1].number))


def load_strategies(
    overrides: dict[str, dict[str, Any]] | None = None, market: str | None = None,
) -> list[Strategy]:
    """Instantiate all strategies, applying per-strategy params from config.yaml.
    `market` ("cash" or "futures") limits the list to one kind.

    A strategy can be switched off with `enabled: false` in its config block.
    """
    overrides = overrides or {}
    out = []
    for key, cls in strategy_classes().items():
        cfg = dict(overrides.get(key, {}))
        if not cfg.pop("enabled", True) or (market and cls.market != market):
            continue
        out.append(cls(cfg))
    return out
