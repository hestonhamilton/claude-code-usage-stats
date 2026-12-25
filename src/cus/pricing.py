from __future__ import annotations

import json
import re
import urllib.request
from pathlib import Path

CACHE_WRITE_5M_MULTIPLIER = 1.25
CACHE_WRITE_1H_MULTIPLIER = 2.00
# Used only when a price entry carries no cache-read rate.
CACHE_READ_MULTIPLIER = 0.10

_PER_MILLION = 1_000_000

# Claude Code sometimes reports dated model ids (e.g.
# "claude-haiku-4-5-20251001"); strip the trailing release date so pricing
# still resolves against the canonical model id.
_DATE_SUFFIX_RE = re.compile(r"-\d{8}$")


def _rates(input_usd: float, output_usd: float, cache_read_usd: float) -> dict[str, float]:
    """Per-token rates from list prices in USD per million tokens."""
    return {
        "input_cost_per_token": input_usd / _PER_MILLION,
        "output_cost_per_token": output_usd / _PER_MILLION,
        "cache_read_input_token_cost": cache_read_usd / _PER_MILLION,
    }


# https://platform.claude.com/docs/en/about-claude/pricing (read 2026-12-24).
# Cache reads are not one fraction of the input price for every model.
DEFAULT_PRICES: dict[str, dict[str, float]] = {
    "claude-fable-5-2": _rates(8, 40, 0.20),
    "claude-fable-5-1": _rates(10, 50, 0.25),
    "claude-fable-5": _rates(10, 50, 1.00),
    "claude-opus-5-6": _rates(4, 20, 0.20),
    "claude-opus-5-5": _rates(4, 20, 0.20),
    "claude-opus-5": _rates(5, 25, 0.50),
    "claude-opus-4-8": _rates(5, 25, 0.50),
    "claude-opus-4-7": _rates(5, 25, 0.50),
    "claude-opus-4-6": _rates(5, 25, 0.50),
    "claude-sonnet-5-6": _rates(2, 10, 0.10),
    "claude-sonnet-5-5": _rates(2, 10, 0.10),
    "claude-sonnet-5": _rates(2, 10, 0.20),
    "claude-sonnet-4-6": _rates(3, 15, 0.30),
    "claude-haiku-4-5": _rates(1, 5, 0.10),
}


def _bare_model_id(model: str) -> str:
    if model.startswith("anthropic/"):
        return model.removeprefix("anthropic/")
    return model


def _strip_date_suffix(model: str) -> str:
    return _DATE_SUFFIX_RE.sub("", model)


def _normalize_model_id(model: str) -> str:
    return _strip_date_suffix(_bare_model_id(model))


def _model_id_candidates(model: str) -> list[str]:
    """Ordered, deduped lookup candidates: exact, anthropic-stripped,
    date-stripped, both stripped."""
    anthropic_stripped = _bare_model_id(model)
    date_stripped = _strip_date_suffix(model)
    both_stripped = _normalize_model_id(model)
    candidates = [model, anthropic_stripped, date_stripped, both_stripped]
    seen: set[str] = set()
    ordered: list[str] = []
    for candidate in candidates:
        if candidate not in seen:
            seen.add(candidate)
            ordered.append(candidate)
    return ordered


def load_prices(path: str | Path | None = None) -> dict[str, dict[str, float]]:
    prices = {model: rates.copy() for model, rates in DEFAULT_PRICES.items()}
    if path is None:
        return prices

    with Path(path).open(encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        return prices

    for model, raw_rates in data.items():
        if not isinstance(model, str) or not isinstance(raw_rates, dict):
            continue
        input_rate = raw_rates.get("input_cost_per_token")
        output_rate = raw_rates.get("output_cost_per_token")
        if not isinstance(input_rate, int | float) or not isinstance(output_rate, int | float):
            continue
        rates = {
            "input_cost_per_token": float(input_rate),
            "output_cost_per_token": float(output_rate),
        }
        cache_read_rate = raw_rates.get("cache_read_input_token_cost")
        if isinstance(cache_read_rate, int | float):
            rates["cache_read_input_token_cost"] = float(cache_read_rate)
        prices[_normalize_model_id(model)] = rates
    return prices


def cache_read_cost_per_token(rates: dict[str, float]) -> float:
    return rates.get(
        "cache_read_input_token_cost", rates["input_cost_per_token"] * CACHE_READ_MULTIPLIER
    )


def cost_for(
    model: str | None,
    input_tokens: int,
    output_tokens: int,
    ephemeral_5m_tokens: int,
    ephemeral_1h_tokens: int,
    cache_read_tokens: int,
    cache_creation_tokens: int,
    prices: dict[str, dict[str, float]],
) -> float | None:
    if model is None:
        return None
    rates = None
    for candidate in _model_id_candidates(model):
        rates = prices.get(candidate)
        if rates is not None:
            break
    if rates is None:
        return None

    input_rate = rates["input_cost_per_token"]
    output_rate = rates["output_cost_per_token"]
    unattributed_cache_write_tokens = 0
    if ephemeral_5m_tokens == 0 and ephemeral_1h_tokens == 0 and cache_creation_tokens > 0:
        unattributed_cache_write_tokens = max(
            0,
            cache_creation_tokens - ephemeral_1h_tokens - ephemeral_5m_tokens,
        )

    return (
        input_tokens * input_rate
        + output_tokens * output_rate
        + (ephemeral_5m_tokens + unattributed_cache_write_tokens)
        * input_rate
        * CACHE_WRITE_5M_MULTIPLIER
        + ephemeral_1h_tokens * input_rate * CACHE_WRITE_1H_MULTIPLIER
        + cache_read_tokens * cache_read_cost_per_token(rates)
    )


def fetch_litellm(url: str, dest_path: str | Path) -> None:
    with urllib.request.urlopen(url) as response:
        data = response.read()
    Path(dest_path).write_bytes(data)
