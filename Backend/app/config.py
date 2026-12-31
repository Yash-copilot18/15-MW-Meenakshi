# app/config.py
"""
Central application configuration.

Values are sourced from environment variables (.env, loaded once at startup in
main.py). Keep all tunable plant/deployment constants here so they can be
changed per-plant without touching business logic.
"""

import os

# ── Plant installed capacity ─────────────────────────────────────────────────
# Nameplate capacity in MW, used for every Performance Ratio calculation.
# Configurable via the INSTALLED_CAPACITY_MW environment variable (or .env) so
# it can be changed per plant WITHOUT editing code.
#
# NOTE: For PR, this should be the capacity the energy is referenced against
# (typically DC nameplate, kWp). See PR validation notes in the dashboard.
INSTALLED_CAPACITY_MW_DEFAULT = 15.0


def get_installed_capacity_mw() -> float:
    """Installed capacity in MW from INSTALLED_CAPACITY_MW (falls back to default)."""
    try:
        val = float(os.getenv("INSTALLED_CAPACITY_MW", ""))
        return val if val > 0 else INSTALLED_CAPACITY_MW_DEFAULT
    except (TypeError, ValueError):
        return INSTALLED_CAPACITY_MW_DEFAULT


def get_installed_capacity_kw() -> float:
    """Installed capacity in kW (derived from the MW configuration)."""
    return get_installed_capacity_mw() * 1000.0


# ── DC array capacity, for Performance Ratio ─────────────────────────────────
# The PR reference capacity, in MWp. This is the array's DC nameplate, NOT the
# 15 MW AC rating: IEC 61724 references energy to the installed generator
# capacity, and for a DC-oversized plant the two are different numbers. Using
# the AC rating puts the ratio above 100% on every clear day, which is an
# artefact of the denominator and not a plant condition.
#
# 19.8 MWp is this plant's measured value, not an assumption. Two independent
# checks over 2026-10-23 to 2026-12-01 agree on it:
#
#   1. Energy. Daily export against daily plane-of-array insolation peaks at
#      19.60 MWh per kWh/m2 (2026-11-15, a short feed day), so a reference
#      capacity below 19.6 MW cannot keep PR at or under 100%. Full days top
#      out at 18.37.
#   2. Power. Active power regressed on GTI across 9,578 unclipped samples
#      (300-850 W/m2, 1-14.5 MW) extrapolates to 16.05 MW at 1000 W/m2 - the
#      output the 15 MW inverters are cutting off. At a system efficiency of
#      0.76-0.84 that implies a DC nameplate of 19.1-21.1 MWp.
#
# The clipping itself is plain in the data: power sits at a hard 15.13-15.18 MW
# ceiling and held at or above 15 MW for 192 minutes on 2026-11-13. A plant
# whose DC capacity equalled its AC rating could not do that.
#
# Set DC_CAPACITY_MWP from the plant's own documents (module count x module Wp)
# as soon as that figure is to hand; it supersedes the measurement above.
DC_CAPACITY_MWP_DEFAULT = 19.8


def get_dc_capacity_mwp() -> float:
    """DC array capacity in MWp from DC_CAPACITY_MWP (falls back to default)."""
    try:
        val = float(os.getenv("DC_CAPACITY_MWP", ""))
        return val if val > 0 else DC_CAPACITY_MWP_DEFAULT
    except (TypeError, ValueError):
        return DC_CAPACITY_MWP_DEFAULT
