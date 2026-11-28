"""Token pricing, so telemetry can record what a run cost in dollars.

Session logs carry token counts (SPEC §5.3), not dollars. The store converts
them at write time using this table, which keeps ``daily_spend()`` a single
cheap aggregate instead of a post-hoc calculation over JSON.

Rates are USD per 1,000,000 tokens. They are deliberately overridable: model
prices change, and a wrong default must not silently corrupt budget
enforcement. Set ``ARGUS_PRICE_IN_PER_1M`` / ``ARGUS_PRICE_OUT_PER_1M`` to
pin exact values, or pass a :class:`PriceBook` explicitly.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

#: Fallback rate (USD per 1M tokens) when the model is not in the table.
DEFAULT_INPUT_RATE = 0.60
DEFAULT_OUTPUT_RATE = 2.40

#: Known model rates, USD per 1M tokens.
PRICE_TABLE: dict[str, tuple[float, float]] = {
    "kimi-k3": (0.60, 2.40),
    "kimi-k3-mini": (0.15, 0.60),
}


@dataclass(frozen=True, slots=True)
class PriceBook:
    """Input/output rates in USD per 1M tokens."""

    input_rate: float = DEFAULT_INPUT_RATE
    output_rate: float = DEFAULT_OUTPUT_RATE

    @classmethod
    def for_model(cls, model: str) -> PriceBook:
        """Rates for ``model`` (exact match, then prefix match, then default)."""
        key = model.strip().lower()
        if key in PRICE_TABLE:
            return cls(*PRICE_TABLE[key])
        for name, rates in PRICE_TABLE.items():
            if key.startswith(name):
                return cls(*rates)
        return cls()

    @classmethod
    def from_settings(cls) -> PriceBook:
        """Rates for the configured model, honouring explicit env overrides."""
        model = "kimi-k3"
        try:
            from argus.config import get_settings

            model = get_settings().llm_model
        except Exception:  # noqa: BLE001 - telemetry must work without config
            pass

        book = cls.for_model(model)
        in_override = os.getenv("ARGUS_PRICE_IN_PER_1M")
        out_override = os.getenv("ARGUS_PRICE_OUT_PER_1M")
        try:
            if in_override:
                book = cls(float(in_override), book.output_rate)
            if out_override:
                book = cls(book.input_rate, float(out_override))
        except ValueError:
            pass
        return book

    def cost(self, tokens_in: int, tokens_out: int) -> float:
        """Dollar cost for a token pair, rounded to 8dp to keep sums stable."""
        total = (
            max(tokens_in, 0) * self.input_rate + max(tokens_out, 0) * self.output_rate
        ) / 1_000_000
        return round(total, 8)


__all__ = ["DEFAULT_INPUT_RATE", "DEFAULT_OUTPUT_RATE", "PRICE_TABLE", "PriceBook"]
