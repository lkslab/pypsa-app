# SPDX-FileCopyrightText: Contributors to PyPSA-Eur <https://github.com/pypsa/pypsa-eur>
#
# SPDX-License-Identifier: MIT
"""
Build future industrial production per country.

This study-specific version keeps the workflow's steel transformation for all
countries except the Netherlands.  For the Netherlands, the configured
``industry.DRI_fraction`` is applied to persistent primary steel.  The study
runs only horizon 2040; German and Belgian steel therefore retain the shipped
2040 DRI share of 0.4 while the Dutch share can vary by scenario.

The unit of production is kt/a.
"""

import logging

import pandas as pd

from scripts._helpers import configure_logging, set_scenario_config
from scripts.prepare_sector_network import get

logger = logging.getLogger(__name__)


if __name__ == "__main__":
    if "snakemake" not in globals():
        from scripts._helpers import mock_snakemake

        snakemake = mock_snakemake("build_industrial_production_per_country_tomorrow")
    configure_logging(snakemake)
    set_scenario_config(snakemake)

    params = snakemake.params.industry
    investment_year = int(snakemake.params.horizon)

    fn = snakemake.input.industrial_production_per_country
    production = pd.read_csv(fn, index_col=0)

    keys = ["Integrated steelworks", "Electric arc"]
    total_steel = production[keys].sum(axis=1)

    st_primary_fraction = get(params["St_primary_fraction"], investment_year)
    configured_dri_fraction = get(params["DRI_fraction"], investment_year)

    if investment_year != 2040:
        raise ValueError(
            "The Dutch-only DRI study overlay is defined for the settled 2040 horizon."
        )

    # The workflow's shipped 2040 DRI share is 0.4.  Keep it for Germany and
    # Belgium; apply the scenario's configured share only to the Netherlands.
    dri_fraction = pd.Series(0.4, index=production.index, dtype=float)
    if "NL" not in dri_fraction.index:
        raise ValueError("The industrial production table has no NL country row.")
    dri_fraction.loc["NL"] = configured_dri_fraction

    int_steel = production["Integrated steelworks"].sum()
    fraction_persistent_primary = st_primary_fraction * total_steel.sum() / int_steel

    dri = (
        dri_fraction
        * fraction_persistent_primary
        * production["Integrated steelworks"]
    )
    production.insert(2, "DRI + Electric arc", dri)

    not_dri = 1 - dri_fraction
    production["Integrated steelworks"] = (
        not_dri
        * fraction_persistent_primary
        * production["Integrated steelworks"]
    )
    production["Electric arc"] = (
        total_steel
        - production["DRI + Electric arc"]
        - production["Integrated steelworks"]
    )

    keys = ["Aluminium - primary production", "Aluminium - secondary production"]
    total_aluminium = production[keys].sum(axis=1)

    key_pri = "Aluminium - primary production"
    key_sec = "Aluminium - secondary production"

    al_primary_fraction = get(params["Al_primary_fraction"], investment_year)
    fraction_persistent_primary = (
        al_primary_fraction * total_aluminium.sum() / (production[key_pri].sum() or 1)
    )

    production[key_pri] = fraction_persistent_primary * production[key_pri]
    production[key_sec] = total_aluminium - production[key_pri]

    production["HVC (mechanical recycling)"] = (
        get(params["HVC_mechanical_recycling_fraction"], investment_year)
        * production["HVC"]
    )
    production["HVC (chemical recycling)"] = (
        get(params["HVC_chemical_recycling_fraction"], investment_year)
        * production["HVC"]
    )

    production["HVC"] *= get(params["HVC_primary_fraction"], investment_year)

    fn = snakemake.output.industrial_production_per_country_tomorrow
    production.to_csv(fn, float_format="%.2f")
