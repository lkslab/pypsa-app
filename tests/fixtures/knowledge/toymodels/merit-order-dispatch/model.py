"""merit-order-dispatch fixture: the shape of a toy model's code, not runnable."""


def build(*, base_mw: float = 5000.0, peak_mw: float = 10500.0):
    """One bus, five generators, one day of load."""
    return {"base_mw": base_mw, "peak_mw": peak_mw}


def solve(n):
    return n
