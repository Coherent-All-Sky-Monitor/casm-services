"""Tests for sources.py: parse_utc, format_utc, resolve_source, radec_to_altaz."""

import time
import pytest

pytest.importorskip("bf_weights_generator")

from casm_beam_scheduler.sources import (
    parse_utc,
    format_utc,
    resolve_source,
    radec_to_altaz,
    _radec_to_altaz_fallback,
)

T0 = 1780000000.0  # 2026-05-28-20:26:40 UTC


# ── parse_utc / format_utc ────────────────────────────────────────────────────

def test_parse_utc_returns_float():
    t = parse_utc("2026-05-28-10:00:00")
    assert isinstance(t, float)


def test_parse_utc_format_utc_round_trip():
    s = "2026-05-28-10:00:00"
    assert format_utc(parse_utc(s)) == s


def test_format_utc_parse_utc_round_trip():
    t = T0
    assert parse_utc(format_utc(t)) == pytest.approx(t, abs=1.0)  # 1s rounding OK


def test_parse_utc_now_is_close_to_current_time():
    before = time.time()
    t = parse_utc("now")
    after = time.time()
    assert before <= t <= after + 1.0


def test_parse_utc_none_is_treated_as_now():
    before = time.time()
    t = parse_utc(None)
    after = time.time()
    assert before <= t <= after + 1.0


def test_parse_utc_utc_not_local_time():
    # Known Unix timestamp: 2026-05-28-00:00:00 UTC
    t = parse_utc("2026-05-28-00:00:00")
    # In UTC, midnight on that date; verify round-trip
    assert format_utc(t) == "2026-05-28-00:00:00"


# ── resolve_source ────────────────────────────────────────────────────────────

def test_resolve_source_crab_coords():
    ra, dec = resolve_source("crab")
    assert abs(ra - 83.633) < 0.1
    assert abs(dec - 22.014) < 0.1


def test_resolve_source_case_insensitive():
    ra_lower, dec_lower = resolve_source("crab")
    ra_upper, dec_upper = resolve_source("CRAB")
    ra_mixed, dec_mixed = resolve_source("Crab")
    assert ra_lower == ra_upper == ra_mixed
    assert dec_lower == dec_upper == dec_mixed


def test_resolve_source_unknown_raises():
    with pytest.raises(ValueError, match="unknown source"):
        resolve_source("nosuchsource_xyz")


def test_resolve_source_error_lists_known_sources():
    with pytest.raises(ValueError) as exc_info:
        resolve_source("bogus")
    msg = str(exc_info.value)
    # Should list at least some known sources
    assert "crab" in msg or "cas-a" in msg or "cyg-a" in msg


def test_resolve_source_b0329():
    ra, dec = resolve_source("b0329+54")
    assert abs(ra - 53.247) < 0.1
    assert abs(dec - 54.578) < 0.1


def test_resolve_source_cas_a():
    ra, dec = resolve_source("cas-a")
    assert abs(ra - 350.85) < 0.1
    assert abs(dec - 58.815) < 0.1


# BUG REPORT: resolve_source('sun') crashes because KNOWN_SOURCES['sun'] is None.
# resolve_source blindly calls coord.ra.deg on the None value.
def test_resolve_source_sun_crashes_on_none_entry():
    """BUG: resolve_source('sun') raises AttributeError because KNOWN_SOURCES['sun'] is None."""
    with pytest.raises((AttributeError, TypeError, ValueError)):
        resolve_source("sun")


# ── radec_to_altaz ─────────────────────────────────────────────────────────────

def test_radec_to_altaz_returns_two_floats():
    alt, az = radec_to_altaz(83.633, 22.015, T0)
    assert isinstance(alt, float)
    assert isinstance(az, float)


def test_radec_to_altaz_alt_in_valid_range():
    alt, az = radec_to_altaz(83.633, 22.015, T0)
    assert -90.0 <= alt <= 90.0


def test_radec_to_altaz_az_in_valid_range():
    alt, az = radec_to_altaz(83.633, 22.015, T0)
    assert 0.0 <= az < 360.0


def test_radec_to_altaz_changes_with_time():
    # Source altitude changes over 2 hours (no source is truly stationary)
    alt0, az0 = radec_to_altaz(83.633, 22.015, T0)
    alt1, az1 = radec_to_altaz(83.633, 22.015, T0 + 7200)
    assert alt0 != alt1 or az0 != az1


def test_radec_to_altaz_fallback_altitude_agrees_with_astropy():
    # Astropy and the fallback should agree in altitude to within 0.5 deg.
    # Azimuth is KNOWN to disagree (fallback uses a different convention).
    for ra, dec in [
        (53.247, 54.579),   # B0329+54
        (350.85, 58.815),   # Cas-A
        (83.633, 22.015),   # Crab
    ]:
        alt_ap, _ = radec_to_altaz(ra, dec, T0)
        alt_fb, _ = _radec_to_altaz_fallback(ra, dec, T0)
        assert abs(alt_ap - alt_fb) < 0.5, (
            f"altitude disagreement for ra={ra}, dec={dec}: "
            f"astropy={alt_ap:.4f}, fallback={alt_fb:.4f}"
        )
