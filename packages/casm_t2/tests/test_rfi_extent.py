"""Extent rule: the verdict itself, and that recording it changes nothing else."""

import asyncio
import dataclasses
import logging
import math
import random
import sqlite3
import threading
import time

import pytest

from casm_t2 import db, events, rfi_extent, timing
from casm_t2.rfi_extent import check_clusters, pulse_dm_reach

SAMP_PER_DM = rfi_extent.SWEEP_SAMP_PER_DM
FILTERS = {"beam_veto": [], "max_nbeam": 32, "dm_floor": 20.0,
           "dm_floor_veto": {"max_dm_lo": 20.6, "min_width": 4}}


def dm_trials():
    """hella's trial list, close enough: 0.5 pc/cc steps that widen with DM."""
    dm, trials = 0.0, []
    while dm <= 1000:
        trials.append(dm)
        dm += 0.518 * (1 + 1.3 * (dm / 900) ** 2)
    return trials


def track(make_cand, snr_of, samp_of, beam=5, width=3):
    """One candidate per DM trial where ``snr_of(dm)`` reaches hella's threshold."""
    return [make_cand(snr=snr_of(dm), beam=beam, width=width, samp=round(samp_of(dm)), dm=dm, dm_idx=i)
            for i, dm in enumerate(dm_trials()) if snr_of(dm) >= rfi_extent.SEARCH_SNR]


def pulse(make_cand, snr, dm0, width, band_mhz, centre_mhz, samp=20000):
    """The DM trials that a dispersed pulse of one S/N and band lights up."""
    f_lo, f_hi = centre_mhz - band_mhz / 2, centre_mhz + band_mhz / 2
    width_s = 2**width * timing.TSAMP_S
    to_top = timing.dispersion_sweep_s(1.0, f_bottom_mhz=centre_mhz) / timing.TSAMP_S

    def snr_of(dm):
        smear_s = timing.dispersion_sweep_s(abs(dm - dm0), f_top_mhz=f_hi, f_bottom_mhz=f_lo)
        return snr * math.sqrt(width_s / (width_s + smear_s))

    return track(make_cand, snr_of, lambda dm: samp - to_top * (dm - dm0), width=width)


def brightest(cands):
    return max(cands, key=lambda c: c.snr)


@pytest.mark.parametrize("band_mhz, centre_mhz",
                         [(93.0, 437.5), (40.0, 420.0), (15.0, 400.0), (15.0, 430.0), (19.0, 460.0)])
@pytest.mark.parametrize("dm0", [30, 57, 350, 800])
@pytest.mark.parametrize("snr, width", [(40, 0), (100, 1), (12, 5), (14, 3), (30, 4), (100, 2)])
def test_a_pulse_is_not_called_rfi(make_cand, snr, width, dm0, band_mhz, centre_mhz):
    cands = pulse(make_cand, snr, dm0, width, band_mhz, centre_mhz)
    # A bright pulse at low DM reaches DM 0, but it is weaker there.
    check, = check_clusters([brightest(cands)], cands)
    assert check.far_dm_trials == 0
    assert not check.is_rfi


@pytest.mark.parametrize("snr, width, seen_snr", [
    (100, 4, 91),      # the profile is no boxcar
    (12.7, 5, 11.2),   # noise
])
def test_a_pulse_with_a_low_peak_is_not_called_rfi(make_cand, snr, width, seen_snr):
    cands = pulse(make_cand, snr, 57, width, band_mhz=15.0, centre_mhz=430.0)
    peak = dataclasses.replace(brightest(cands), snr=seen_snr)
    check, = check_clusters([peak], cands)
    assert (check.far_dm_trials, check.is_rfi) == (0, False)


def test_the_next_trials_are_never_far(make_cand):
    """A faint narrow pulse can be found in any of its neighbours by noise."""
    trials = dm_trials()[196:203]
    cands = [make_cand(snr=10.0, dm=dm, dm_idx=196 + i, samp=20000, width=0) for i, dm in enumerate(trials)]
    check, = check_clusters([cands[3]], cands)
    assert check.far_dm_trials == 0


@pytest.mark.parametrize("n_trials, is_rfi", [(2, False), (3, True)])
def test_three_far_trials_make_it_rfi(make_cand, n_trials, is_rfi):
    peak = make_cand(snr=12.0, dm=200.0, dm_idx=380, samp=20000, width=2)
    far = 200.0 + pulse_dm_reach(12.0, 2, 200.0) + 5
    cands = [make_cand(snr=11, dm=far + i, dm_idx=400 + i, samp=19990) for i in range(n_trials)]
    check, = check_clusters([peak], [peak, *cands])
    assert (check.far_dm_trials, check.is_rfi) == (n_trials, is_rfi)


@pytest.mark.parametrize("freq_mhz", [395.0, 437.0, 470.0])
def test_a_narrowband_burst_is_rfi(make_cand, freq_mhz):
    samp_per_dm = timing.dispersion_sweep_s(1.0, f_bottom_mhz=freq_mhz) / timing.TSAMP_S
    cands = track(make_cand, lambda dm: 13.0 if dm <= 400 else 0.0, lambda dm: 20000 - samp_per_dm * dm)
    peak = next(c for c in cands if c.dm > 200)
    check, = check_clusters([peak], cands)
    assert check.far_dm_trials >= rfi_extent.MIN_FAR_TRIALS
    assert check.is_rfi


def test_a_dm0_burst_is_rfi(make_cand):
    leak = make_cand(snr=14.0, dm=30.0, dm_idx=58, samp=20000)
    dm0 = make_cand(snr=25.0, dm=0.0, dm_idx=0, samp=20100)
    check, = check_clusters([leak], [leak, dm0])
    assert (check.far_dm_trials, check.low_dm_snr, check.is_rfi) == (1, 25.0, True)


def test_a_dm0_candidate_as_bright_as_the_peak_is_enough(make_cand):
    leak = make_cand(snr=14.0, dm=30.0, dm_idx=58, samp=20000)
    dm0 = make_cand(snr=14.0, dm=8.0, dm_idx=15, samp=20100)
    assert check_clusters([leak], [leak, dm0])[0].is_rfi


def test_a_dm0_candidate_that_is_weaker_or_outside_the_sweep_is_not_enough(make_cand):
    peak = make_cand(snr=14.0, dm=30.0, dm_idx=58, samp=20000)
    weaker = make_cand(snr=13.9, dm=0.0, dm_idx=0, samp=20100)
    before = make_cand(snr=50.0, dm=0.0, dm_idx=0, samp=20000 - 100)
    after_the_sweep = make_cand(snr=50.0, dm=0.0, dm_idx=0, samp=20000 + round(31 * SAMP_PER_DM) + 100)
    check, = check_clusters([peak], [peak, weaker, before, after_the_sweep])
    assert (check.low_dm_snr, check.is_rfi) == (13.9, False)


def test_far_trials_count_once_and_only_in_the_same_beam_and_fan(make_cand):
    peak = make_cand(snr=12.0, dm=200.0, dm_idx=380, samp=20000, width=2)
    far = 200.0 + pulse_dm_reach(12.0, 2, 200.0) + 5
    same_trial = [make_cand(snr=11, dm=far, dm_idx=400, samp=19990 + i) for i in range(5)]
    other_beam = [make_cand(snr=11, dm=far, dm_idx=410 + i, samp=19990, beam=6) for i in range(5)]
    wrong_side = [make_cand(snr=11, dm=far, dm_idx=420 + i, samp=20200) for i in range(5)]
    too_far = [make_cand(snr=11, dm=far + rfi_extent.FAR_RANGE_DM, dm_idx=430 + i, samp=19990)
               for i in range(5)]
    check, = check_clusters([peak], [peak, *same_trial, *other_beam, *wrong_side, *too_far])
    assert (check.far_dm_trials, check.is_rfi) == (1, False)


def test_reach_grows_with_snr_and_width():
    assert pulse_dm_reach(12, 2, 100) <= pulse_dm_reach(20, 2, 100) < pulse_dm_reach(20, 4, 100)


# ------------------------------------------------------------------- in t2d

def verdicts(d):
    return d.conn.execute(
        "SELECT c.samp, x.is_rfi, x.far_dm_trials, x.low_dm_snr FROM rfi_extent x"
        " JOIN clusters c ON c.id = x.cluster_id ORDER BY c.samp").fetchall()


def one_event(make_cand, snr=20.0, samp=30000, dm=250.0, beam=5):
    return [make_cand(snr=snr - 0.1 * i, samp=samp + i, dm=dm, beam=beam) for i in range(6)]


def test_off_unless_the_config_asks(daemon, ingest, make_cand):
    d = daemon()
    ingest(d, one_event(make_cand))
    assert d.conn.execute("SELECT count(*) FROM clusters").fetchone()[0] == 1
    assert verdicts(d) == []


def test_the_gulp_before_counts_and_older_ones_do_not(daemon, ingest, make_cand):
    d = daemon(filters={**FILTERS, "record_rfi_extent": True})
    utc_start = "2026-12-01-00:00:00"
    dm0 = [make_cand(snr=40.0, dm=0.0, dm_idx=0, samp=29990, beam=beam) for beam in (5, 9)]
    ingest(d, [dm0[0]], utc_start=utc_start, gulp=2)     # beam 5: two gulps before
    ingest(d, [dm0[1]], utc_start=utc_start, gulp=3)     # beam 9: the gulp before
    ingest(d, one_event(make_cand, beam=5, samp=30000) + one_event(make_cand, beam=9, samp=36000),
           utc_start=utc_start, gulp=4)
    ingest(d, one_event(make_cand, beam=9, samp=29991), utc_start=utc_start, gulp=4)
    by_samp = {samp: (is_rfi, low) for samp, is_rfi, _, low in verdicts(d)}
    assert by_samp[30000] == (0, 0.0)
    assert by_samp[29991] == (1, 40.0)


def test_all_candidates_of_the_gulp_count(daemon, ingest, make_cand):
    d = daemon(filters={**FILTERS, "record_rfi_extent": True})
    samp_per_dm = timing.dispersion_sweep_s(1.0, f_bottom_mhz=437.0) / timing.TSAMP_S
    burst = track(make_cand, lambda dm: 14.0 - dm / 200, lambda dm: 30000 - samp_per_dm * dm)
    ingest(d, burst)
    peaks = [dataclasses.replace(brightest(burst), snr=snr, samp=samp, dm=dm, dm_idx=dm_idx, width=width)
             for snr, samp, dm, dm_idx, width in d.conn.execute(
                 "SELECT snr, samp, dm, dm_idx, width FROM clusters ORDER BY samp")]
    assert len(burst) > 500 and peaks
    assert verdicts(d) == [(p.samp, int(c.is_rfi), c.far_dm_trials, c.low_dm_snr)
                           for p, c in zip(peaks, check_clusters(peaks, burst))]


def test_a_gulp_of_another_observation_or_without_a_number_stands_alone(daemon, make_cand):
    d = daemon(filters={**FILTERS, "record_rfi_extent": True})
    old, new, unnumbered = [make_cand(snr=11)], [make_cand(snr=12)], [make_cand(snr=13)]
    d._flushed_cands.extend([(("2026-12-01-00:00:00", 3), old), (("2026-12-01-05:00:00", 4), new),
                             ((None, None), unnumbered)])
    assert d._gulp_and_previous(("2026-12-01-05:00:00", 4)) == new
    assert d._gulp_and_previous((None, None)) == unnumbered


def test_a_slow_dump_request_does_not_lose_the_candidates(daemon, ingest, make_cand, monkeypatch):
    """Later gulps are flushed while the request waits for its answer."""
    d = daemon(filters={**FILTERS, "record_rfi_extent": True})

    async def slow_trigger(*args, **kwargs):
        d._flushed_cands.extend((("later", g), []) for g in range(10))

    monkeypatch.setattr(d, "_trigger", slow_trigger)
    ingest(d, [*one_event(make_cand), make_cand(snr=40.0, dm=0.0, dm_idx=0, samp=30010)])
    assert (30000, 1, 0, 40.0) in verdicts(d)


def random_gulps(make_cand, n_gulps=12):
    rng = random.Random(4)
    for g in range(1, n_gulps + 1):
        cands = []
        for _ in range(rng.randint(0, 6)):
            beam, dm = rng.randrange(512), rng.choice([0.0, 25.0, 57.0, 300.0, 345.0])
            snr = rng.uniform(11, 60)
            cands += [make_cand(snr=snr - 0.2 * i, beam=beam, dm=dm + 0.5 * (i % 3), dm_idx=int(2 * dm) + i % 3,
                                width=rng.randint(1, 5), samp=8192 * g + rng.randrange(7000) // 50 + i)
                      for i in range(rng.randint(1, 9))]
        yield g, cands


def test_recording_changes_no_cluster_and_no_trigger(daemon, ingest, make_cand, monkeypatch):
    seen = []
    for record in (False, True):
        names = iter(range(10**6))
        monkeypatch.setattr(events, "new_event_name", lambda *a, **k: f"261201{next(names):06d}")
        d = daemon(filters={**FILTERS, "record_rfi_extent": record}, occupancy={"min_beams": 4})
        for g, cands in random_gulps(make_cand):
            ingest(d, cands, utc_start="2026-12-01-00:00:00", gulp=g)
        tables = [d.conn.execute(sql).fetchall() for sql in (
            "SELECT id, name, samp, snr, dm, width, beam, n_members, tier, tags FROM clusters ORDER BY id",
            "SELECT id, cluster_id, candname, action, detail FROM triggers ORDER BY id",
            "SELECT gulp, n_cands, n_clusters, n_stored, n_would FROM gulp_stats ORDER BY id")]
        seen.append(tables)
        assert len(tables[0]) > 10 and len(tables[1]) > 3
        assert len(verdicts(d)) == (len(tables[0]) if record else 0)
    assert seen[0] == seen[1]
    assert not any("extent" in row[-1] for row in seen[1][0])


def test_a_failing_rule_costs_only_the_verdict(daemon, ingest, make_cand, monkeypatch, caplog):
    d = daemon(filters={**FILTERS, "record_rfi_extent": True})
    monkeypatch.setattr(rfi_extent, "check_clusters", lambda *a: 1 / 0)
    with caplog.at_level(logging.ERROR, logger="t2d"):
        ingest(d, one_event(make_cand))
    assert d.conn.execute("SELECT count(*) FROM clusters").fetchone()[0] == 1
    assert d.conn.execute("SELECT action FROM triggers").fetchall() == [("suppressed_commissioning",)]
    assert "1 clusters have no verdict" in caplog.text


def test_the_dump_request_does_not_wait_for_the_rule(daemon, make_cand, monkeypatch):
    """The trigger row exists before the rule starts, and the rule runs off the event loop."""
    from tests.conftest import FakeReader, FakeWriter, make_payload
    d = daemon(filters={**FILTERS, "record_rfi_extent": True})
    seen = {}

    def slow_rule(peaks, cands):
        with sqlite3.connect(d.db_path) as conn:
            seen["triggers"] = conn.execute("SELECT count(*) FROM triggers").fetchone()[0]
        seen["thread"] = threading.current_thread()
        time.sleep(0.5)
        return [rfi_extent.ExtentCheck(0, 0.0, False) for _ in peaks]

    async def run():
        payload = make_payload(one_event(make_cand))
        await d._handle(FakeReader(payload), FakeWriter(), job=0)
        longest, last = 0.0, time.monotonic()
        while d.tasks:
            await asyncio.sleep(0.01)
            now = time.monotonic()
            longest, last = max(longest, now - last), now
        return longest

    monkeypatch.setattr(rfi_extent, "check_clusters", slow_rule)
    longest_stall_s = asyncio.run(run())
    assert seen["triggers"] == 1
    assert seen["thread"] is not threading.main_thread()
    assert longest_stall_s < 0.4
    assert len(verdicts(d)) == 1


def test_a_full_gulp_is_checked_well_inside_a_gulp(make_cand):
    """20,000 candidates and 1000 clusters take a small part of the 8.6 s between gulps."""
    rng = random.Random(1)
    cands = [make_cand(snr=rng.uniform(10, 30), beam=rng.randrange(40), dm_idx=rng.randrange(1373),
                       dm=rng.uniform(0, 1000), samp=rng.randrange(16384)) for _ in range(40000)]
    t0 = time.perf_counter()
    assert len(check_clusters(cands[:1000], cands)) == 1000
    assert time.perf_counter() - t0 < 2.0


def test_a_reused_cluster_id_gets_the_new_verdict(conn):
    db.insert_rfi_extent(conn, [(1, rfi_extent.ExtentCheck(50, 0.0, True))])
    db.insert_rfi_extent(conn, [(1, rfi_extent.ExtentCheck(0, 0.0, False))])
    assert conn.execute("SELECT cluster_id, is_rfi FROM rfi_extent").fetchall() == [(1, 0)]


def test_a_database_made_before_the_table_gets_it(tmp_path):
    path = tmp_path / "old.sqlite"
    db.connect(path).close()
    with sqlite3.connect(path) as conn:
        conn.execute("DROP TABLE rfi_extent")
    conn = db.connect(path)
    assert conn.execute("SELECT count(*) FROM rfi_extent").fetchone() == (0,)
    conn.close()
