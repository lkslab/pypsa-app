"""Unit prices from the billing settings, in micro-units of the billing currency."""

from decimal import Decimal

from pypsa_app.backend.settings import LlmPrice, current

_SECONDS_PER_HOUR = Decimal(3600)
# Currency per million tokens is micro-units per token, so token prices pass through.
_MICRO = Decimal(1_000_000)


def llm_price(model: str) -> LlmPrice | None:
    return current().billing_llm_prices.get(model)


def token_unit_prices(price: LlmPrice) -> dict[str, Decimal]:
    """Micro-units per token for each token class."""
    return {
        name: Decimal(str(getattr(price, name)))
        for name in ("input", "output", "cache_read", "cache_write")
    }


def _per_core_second(core_hour_rate: float) -> Decimal:
    return Decimal(str(core_hour_rate)) * _MICRO / _SECONDS_PER_HOUR


def exec_unit_price() -> Decimal:
    """Micro-units per exec-host core-second."""
    return _per_core_second(current().billing_exec_cpu_hour_rate)


def backend_unit_price(name: str) -> Decimal:
    """Micro-units per core-second on a compute backend, zero when unpriced."""
    return _per_core_second(current().billing_backend_core_hour_rates.get(name, 0))


def any_priced() -> bool:
    """Whether any price is set, so a zero total reads as free or as unpriced."""
    settings = current()
    return (
        bool(settings.billing_llm_prices)
        or settings.billing_exec_cpu_hour_rate > 0
        or any(rate > 0 for rate in settings.billing_backend_core_hour_rates.values())
    )
