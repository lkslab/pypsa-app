"""Price lookups read the billing settings."""

from decimal import Decimal

from pypsa_app.backend.services.metering import prices
from pypsa_app.backend.settings import LlmPrice, install_overrides


def test_llm_price_and_token_unit_prices() -> None:
    install_overrides(
        billing_llm_prices={
            "m": {"input": 3, "output": 15, "cache_read": 0.3, "cache_write": 3.75}
        }
    )
    price = prices.llm_price("m")
    assert price == LlmPrice(input=3, output=15, cache_read=0.3, cache_write=3.75)
    assert prices.llm_price("other") is None
    assert prices.token_unit_prices(price) == {
        "input": Decimal("3"),
        "output": Decimal("15"),
        "cache_read": Decimal("0.3"),
        "cache_write": Decimal("3.75"),
    }


def test_exec_and_backend_rates_are_per_core_second() -> None:
    install_overrides(
        billing_exec_cpu_hour_rate=3600, billing_backend_core_hour_rates={"hpc": 36}
    )
    assert prices.exec_unit_price() == Decimal(1_000_000)
    assert prices.backend_unit_price("hpc") == Decimal(10_000)
    assert prices.backend_unit_price("nope") == Decimal(0)
