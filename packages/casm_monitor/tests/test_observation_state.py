"""Control daemons being alive must not imply an active observation."""
import pytest

pytest.importorskip("casm_io")

from casm_monitor.observation_state import observation_state
from casm_monitor.web.observation import build_observation
from casm_monitor.web.status import build_status

NOW = 1796925960.0


def snapshot(identity="none", dump=0, beam=0, search=0, age=10, daemons="running"):
    return {name: {"value": value, "ts": NOW - age} for name, value in {
        "obs.utc_start": identity, "obs.n_corr_dump": dump, "obs.n_bfcorr": beam,
        "obs.n_hella": search, "obs.daemons_state": daemons}.items()}


@pytest.mark.parametrize("daemons", ["running", "stopping", "stopped", "lmc_unreachable"])
def test_observation_off_independently_of_control_daemons(daemons):
    rows = snapshot(daemons=daemons)
    result = observation_state(rows, NOW)
    assert result["value"] == "off"
    assert result["age_s"] == 10
    assert "local" in result["reason"]
    status = build_status(rows, {"obs": 30}, now=NOW)["items"]
    assert status["obs_state"]["value"] == "off"
    assert status["obs_state"]["state"] == "warn"
    assert status["obs_daemons_state"]["value"] == daemons
    assert "obs.state" not in rows  # derived, never written into collector records


@pytest.mark.parametrize("search", [0, 4])
def test_recording_is_distinct_from_search_health(search):
    rows = snapshot("2026-12-09-17:00:00", dump=3, beam=3, search=search)
    assert observation_state(rows, NOW)["value"] == "running"


@pytest.mark.parametrize("values", [dict(beam=3), dict(search=4), dict(dump=1),
                                   dict(identity="2026-12-09-17:00:00")])
def test_partial_or_transition_evidence_does_not_claim_off_or_running(values):
    assert observation_state(snapshot(**values), NOW)["value"] == "partial"


@pytest.mark.parametrize("initial", [snapshot(), snapshot("2026-12-09-17:00:00", dump=3)])
def test_fresh_daemon_read_does_not_refresh_stale_process_evidence(initial):
    for row in initial.values():
        row["ts"] = NOW - 121
    initial["obs.daemons_state"]["ts"] = NOW
    result = observation_state(initial, NOW)
    assert result["value"] == "unknown"
    assert result["age_s"] == 121
    assert build_status(initial, {"obs": 30}, now=NOW)["items"]["obs_state"]["state"] == "stale"


@pytest.mark.parametrize("key", ["obs.utc_start", "obs.n_corr_dump", "obs.n_bfcorr", "obs.n_hella"])
def test_incomplete_or_mixed_poll_cannot_turn_an_observation_off(key):
    rows = snapshot()
    del rows[key]
    assert observation_state(rows, NOW)["value"] == "unknown"
    rows = snapshot()
    rows[key]["ts"] -= 30
    assert observation_state(rows, NOW)["value"] == "unknown"


@pytest.mark.parametrize("value", [None, -1, 0.5, True, "0", float("nan")])
def test_invalid_counts_are_not_treated_as_zero(value):
    rows = snapshot()
    rows["obs.n_corr_dump"]["value"] = value
    assert observation_state(rows, NOW)["value"] == "unknown"


def test_overview_exposes_observation_and_daemons_separately(settings, store):
    for name, row in snapshot().items():
        store.put_scalar(name, row["value"], ts=row["ts"])
    result = build_observation(settings, store, now=NOW)["observation"]
    assert result["id"] == "none"
    assert result["state"]["value"] == "off"
    assert result["daemons"]["value"] == "running"
    assert result["processes"]["n_corr_dump"]["value"] == 0


def test_failed_or_unavailable_process_probe_is_unknown():
    assert observation_state({}, NOW)["value"] == "unknown"
    rows = snapshot()
    rows["obs.n_corr_dump"]["ts"] = float("nan")
    assert observation_state(rows, NOW)["value"] == "unknown"
