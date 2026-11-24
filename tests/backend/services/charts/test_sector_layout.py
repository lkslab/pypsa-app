import math

from pypsa_app.backend.services.charts.sources.sector_layout import _round


def test_round_drops_the_sign_of_zero() -> None:
    assert math.copysign(1.0, _round(-0.00001)) == 1.0
    assert _round(-1.23456) == -1.2346
