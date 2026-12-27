"""Pulsar history: one ledger section per pulsar, folds only, and no silent loss of a row."""
import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from casm_monitor.web import source_history as sh

LEDGER = '''# Pulsar fold ledger

## B0329+54 attempt table

| date | dir | config | outcome |
|---|---|---|---|
| 2026-11-18 | none | tracked | DETECTIONS in every beam |
| 2026-12-25 | none | DETECTION with a column missing |

(A note between rows of the same section.)

| 2026-12-24 | none | live search | **SINGLE PULSES, live**: DETECTION of two pulses |
| 2026-12-26 | none | tracked | NON-DETECTION, no single pulses either |

## Fold recipe and DM-lock caveat

| 2026-01-01 | none | not a ledger row | DETECTION |

## Other targets: Crab (B0531+21) folds

| date | dir | config | outcome |
|---|---|---|---|
| 2026-12-23 | `{root}/` (`crab_beam{{3,4}}/fold/`) | tracked | **FIRST CRAB FOLD DETECTIONS.** Full track (`crab_track/fold/`). IB 5.04, non-detections |

## Other targets: B1133+16 attempts

| date | dir | config | outcome |
|---|---|---|---|
| 2026-08-24 | none | tracked | NON-DETECTION, INCONCLUSIVE. Not a detection of the flux |
| 2026-12-23 | none | beam 4 | **FIRST B1133 DETECTION**. Kit chain: non-detection. More in `{root}/b1133_track/fold/` |
'''

@pytest.fixture
def wiki(tmp_path):
    root = tmp_path / 'night'
    for name in ('crab_beam3', 'crab_beam4', 'crab_track', 'b1133_track', 'b0329_beam0'):
        (root / name / 'fold').mkdir(parents=True)
        (root / name / 'fold' / f'{name}_pdmp.png').write_bytes(b'png')
    (tmp_path / 'detections.md').write_text(LEDGER.format(root=root))
    return tmp_path


@pytest.fixture
def anywhere(tmp_path, monkeypatch):
    monkeypatch.setattr(sh, 'site_value', lambda name: str(tmp_path))


def test_each_pulsar_reads_its_own_section(wiki):
    dates = {key: [r['date'] for r in sh.attempt_rows(wiki, key)] for key in sh.PULSARS}
    assert dates == {'B0329': ['2026-12-26', '2026-11-18'], 'B1133': ['2026-12-23', '2026-08-24'], 'CRAB': ['2026-12-23']}


def test_first_status_word_wins_over_a_null_named_later(wiki):
    assert sh.attempt_rows(wiki, 'CRAB')[0]['status'] == 'detection'
    assert [r['status'] for r in sh.attempt_rows(wiki, 'B1133')] == ['detection', 'non_detection']


def test_reviewed_row_leads_its_date(tmp_path, monkeypatch):
    rows = [f'| 2026-12-23 | none | {beam} | DETECTION |' for beam in ('grid beam', 'tracked beam')]
    (tmp_path / 'detections.md').write_text('## Other targets: B1133+16 attempts\n' + '\n'.join(rows))
    assert [r['config'] for r in sh.attempt_rows(tmp_path, 'B1133')] == ['grid beam', 'tracked beam']
    monkeypatch.setattr(sh, 'LEADS_DATE', {hashlib.sha256(rows[1].encode()).hexdigest()[:16]})
    assert [r['config'] for r in sh.attempt_rows(tmp_path, 'B1133')] == ['tracked beam', 'grid beam']


def test_row_with_a_missing_column_is_reported(wiki):
    source = sh.source_history('B0329', wiki)['sources'][0]
    assert source['unreadable_rows'] == ['2026-12-25']
    assert '2026-12-25' not in [r['date'] for r in source['attempts']]


def test_plots_of_a_night_shared_by_pulsars_stay_apart(wiki, anywhere):
    def names(key):
        return [Path(p).name for p in sh.images_for(sh.attempt_rows(wiki, key)[0], wiki)[0]]
    assert names('CRAB') == ['crab_beam3_pdmp.png', 'crab_beam4_pdmp.png', 'crab_track_pdmp.png']
    # a folder named only in the outcome text
    assert names('B1133') == ['b1133_track_pdmp.png']


def test_rows_about_single_pulses_are_not_folds(wiki):
    assert '2026-12-24' not in [r['date'] for r in sh.attempt_rows(wiki)]
    # words later in the outcome do not take a fold away
    assert sh.attempt_rows(wiki)[0]['date'] == '2026-12-26'


def test_fold_facts_belong_to_the_unchanged_row(wiki, monkeypatch):
    line = '| 2026-11-18 | none | tracked | DETECTIONS in every beam |'
    monkeypatch.setattr(sh, 'FOLD_FACTS', {hashlib.sha256(line.encode()).hexdigest()[:16]: ('40.7', 599, 'tracking', 15)})
    rows = {r['date']: r['fold'] for r in sh.attempt_rows(wiki)}
    assert rows == {'2026-12-26': None, '2026-11-18': dict(snr='40.7', minutes=599, beam='tracking', antennas=15)}


@pytest.mark.parametrize('rebuilt,since', [(None, None), (1766016000., '2025-12-18')])
def test_reply_names_the_first_date_of_the_array_as_it_is_now(wiki, rebuilt, since):
    app = FastAPI()
    app.include_router(sh.build_router(wiki))
    app.state.settings = SimpleNamespace(snap_rewired_ts=rebuilt)
    assert TestClient(app).get('/api/sources?q=B0329').json()['array_since'] == since


def test_routes_serve_each_pulsar_and_refuse_other_names(wiki, anywhere):
    app = FastAPI()
    app.include_router(sh.build_router(wiki))
    client = TestClient(app)
    source = client.get('/api/sources?q=Crab').json()['sources'][0]
    assert source['name'] == 'Crab pulsar'
    url = source['attempts'][0]['artifacts'][0]['url']
    assert client.get(url).content == b'png'
    assert client.get(url.replace('/CRAB/', '/B0329/')).status_code == 404
    assert client.get(url.replace('/CRAB/', '/other/')).status_code == 404
