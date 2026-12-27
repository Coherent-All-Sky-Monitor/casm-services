"""Read the canonical pulsar fold ledger; expose bounded saved evidence only."""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response

from casm_io.site import site_path, site_value

from ..collectors import rowmap

MAX_ENTRIES = 3000
MAX_IMAGES = 80

# Selector key: display name, the text that marks its section in detections.md, and aliases.
PULSARS = {
    'B0329': ('B0329+54', 'B0329+54 attempt table', {'b0329', 'b0329+54', '0329', 'psrb0329+54'}),
    'B1133': ('B1133+16', 'B1133+16 attempts', {'b1133', 'b1133+16', '1133', 'psrb1133+16'}),
    'CRAB': ('Crab pulsar', 'Crab (B0531+21) folds', {'crab', 'crabpulsar', 'b0531', 'b0531+21', 'psrb0531+21'}),
}

# Reviewed against detections.md. The outcome text of these rows does not start
# its claim with a status word, or words it another way. Key the exact row, not
# date or S/N: a changed row needs a new review. This is presentation metadata,
# not a new fold result.
REVIEWED_STATUS = {
    'd8fd9c09b1b18db5': 'detection',  # May 25: offline alpha sweep
    '205419a1cff82bff': 'detection',  # May 28: factorial folds
    'e0ea59272d3ebda5': 'detection',  # June 2: five beams
    '194246c7a45e3916': 'detection',  # June 3: SVD, not the null StEFCal controls
    'e8be8370fd5eec66': 'detection',  # June 3: CB - s*IB sweep
    'b97aebbc6dc1eb8d': 'detection',  # June 4: three beams
    '050699714b6087f0': 'detection',  # August 5: uniform no-26
    '9676b1f768aaf51d': 'detection',  # August 20: coherent beam 478
    '1a545e9a2a64cb94': 'detection',  # December 23: tracked and grid beams, 36 antennas
}
# Prefer relevant PDMP folds over alphabetical control/low-altitude folds or
# summary collages. Only promote files already in the bounded inventory.
HEADLINE_PDMP = {
    'd8fd9c09b1b18db5': None,  # Available PNGs are free-DM artifact fits, not the at-par result.
    'e0ea59272d3ebda5': 'b0329_detections_2026-06-02/beam001_full_clfd.png',
    '194246c7a45e3916': 'window_refold/beam_9_b0329_svd_clfd_pdmp.png',
    'b97aebbc6dc1eb8d': 'beam002_pdmp.png',
    '014ab7677a0f4deb': 'dmlocked_clfd/aug04_beam08_matched_just_after_clfd_DMlocked.png',
    '050699714b6087f0': 'dmlocked_corr/b21_full_corr_DMlocked.png',
    '9676b1f768aaf51d': 'b478_aug20_corr_pdmp.png',
    '989eb3fe702a4636': 'trk0824_b0329_hialt_pdmp.png',
    '15532027225f21e5': 'b0329_tracked/b257_C_rf_pdmp.png',
    '1a545e9a2a64cb94': 'b0329_track65/fold/b0329_track65_clk_pdmp_titled.png',
    'ebcce9c81c218bc4': 'crab_track66/fold/crab_track66_clkref_pdmp_titled.png',
    'ba5684db2dde0cae': 'b1133_beam4/fold/b1133_beam4_nozdrefrot_lock_pdmp_titled.png',
    'c726773c0120ed39': 'b1133_track67/fold/b1133_track67_nozdrot_lock_pdmp_titled.png',
}
# Rows whose figure leads a date that has several rows.
LEADS_DATE = {
    'c726773c0120ed39',  # December 23: tracked B1133 beam, longer and stronger than the grid beam
}
# The fold that a card shows, in numbers: S/N, minutes on source, beam and antennas in it.
# S/N and time are the ones printed on its figure. Without a figure they are the ledger's.
# None is not recorded.
FOLD_FACTS = {
    '502910aef0657886': ('9.2', 99, 'fixed', None),
    'cd25b89a75a31191': ('12.6', 63, 'fixed', None),
    'd8fd9c09b1b18db5': ('14.4', None, 'fixed', None),
    '205419a1cff82bff': ('10–13', None, 'fixed', None),
    'e0ea59272d3ebda5': ('10.9', 90, 'fixed', None),
    '194246c7a45e3916': ('10.8', 140, 'fixed', None),
    'b97aebbc6dc1eb8d': ('9.3', 91, 'fixed', None),
    '014ab7677a0f4deb': ('18.7', 63, 'fixed', 18),
    '050699714b6087f0': ('21.8', 91, 'fixed', 17),
    '9676b1f768aaf51d': ('11.9', 79, 'fixed', 16),
    '989eb3fe702a4636': ('7.0', 60, 'tracking', 16),
    '50df6a691ee47bc6': ('17.6', 82, 'fixed', 17),
    '5a11f70915ddfea3': ('20.5', 90, 'fixed', 17),
    '15532027225f21e5': ('40.7', 599, 'tracking', 15),
    '1a545e9a2a64cb94': ('302.5', 405, 'tracking', 36),
    'ebcce9c81c218bc4': ('45.3', 444, 'tracking', 36),
    'ba5684db2dde0cae': ('8.1', 91, 'fixed', 36),
    'c726773c0120ed39': ('42.7', 513, 'tracking', 36),
}
# The first of these words in the outcome prose is the status of a row.
STATUS_WORDS = (('NON-DETECTION', 'non_detection'), ('CONTESTED', 'contested'), ('DETECTION', 'detection'))


def source_key(query: str) -> str | None:
    name = query.strip().lower().replace(' ', '')
    return next((key for key, (_, _, aliases) in PULSARS.items() if name in aliases), None)


def _status(outcome: str) -> str:
    """First status word in the prose: a detection can mention its own nulls later."""
    # backticked spans are filenames/paths (e.g. `..._cb_detection.png`), not claims
    prose = re.sub(r'`[^`]+`', '', outcome.upper())
    if prose.startswith('NULL'):
        return 'non_detection'
    match = re.search('|'.join(word for word, _ in STATUS_WORDS), prose)
    return dict(STATUS_WORDS)[match.group()] if match else 'recorded_attempt'


def _fold_facts(identity: str) -> dict | None:
    facts = FOLD_FACTS.get(identity)
    return dict(zip(('snr', 'minutes', 'beam', 'antennas'), facts)) if facts else None


def _single_pulses(outcome: str) -> bool:
    """A row about single pulses, not a fold: its outcome opens with those words, after an optional source name."""
    return re.match(r'\W*(\S+ )?(live )?single pulse', outcome, re.I) is not None


def _section(text: str, marker: str) -> str:
    """The body under the level-2 heading that contains marker."""
    for part in re.split(r'^## ', text, flags=re.M)[1:]:
        heading, _, body = part.partition('\n')
        if marker in heading:
            return body
    return ''


def _paths(text: str) -> list[str]:
    """Backticked entries of a ledger cell, braces expanded, without globs or '..'."""
    return [t for entry in re.findall(r'`([^`]+)`', text) for t in _expand_braces(entry)
            if '..' not in Path(t).parts and not any(c in t for c in '*{}')]


def _roots(directory: str, outcome: str, key: str) -> list[str]:
    """Folders to scan for plots: absolute paths, or the subfolders a row names.

    One night's folder can hold folds of several pulsars. A row that names
    subfolders after its pulsar (`crab_beam3/fold/`) gets those only.
    """
    allowed = tuple(root.rstrip('/') + '/' for root in site_value('evidence_roots').split(':') if root)
    named, told = _paths(directory), [t for t in _paths(outcome) if t.endswith('/')]
    below = [t for t in named if t.endswith('/') and not t.startswith('/')]
    shared = any(key.lower() in t.lower() for t in below)
    roots = []
    for root in (t.rstrip('/') for t in named if t.startswith(allowed)):
        own = [str(Path(root) / t) for t in below + told if shared and not t.startswith('/') and (Path(root) / t).is_dir()]
        roots += own or [root]
    roots += [t.rstrip('/') for t in told if t.startswith(allowed)]
    return list(dict.fromkeys(roots))


def ledger_rows(wiki: Path | None = None, key: str = 'B0329') -> tuple[list[dict], list[str]]:
    """Folds of one pulsar and the dates of rows that do not have the four columns.

    A row about single pulses is left out: this page shows folds.

    Preserve ledger prose, including nulls and retractions; never infer S/N.
    """
    wiki = site_path("wiki_dir", override=wiki)
    path = wiki / 'detections.md'
    if not path.is_file() or path.stat().st_size > 1_000_000:
        return [], []
    name, marker, _ = PULSARS[key]
    rows, unreadable = [], []
    for line in _section(path.read_text(), marker).splitlines():
        if not re.match(r'^\| 20\d\d-\d\d-\d\d', line):
            continue
        cols = re.split(r'(?<!\\)\|', line)[1:-1]
        if len(cols) != 4:
            unreadable.append(line[2:12])
            continue
        date, directory, config, outcome = [x.strip().replace('\\|', '|') for x in cols]
        if _single_pulses(outcome):
            continue
        identity = hashlib.sha256(line.encode()).hexdigest()[:16]
        status = _status(outcome)
        if status == 'recorded_attempt':
            status = REVIEWED_STATUS.get(identity, status)
        rows.append(dict(id=identity, date=date, source=name, directory=directory,
                         config=config, outcome=outcome, status=status,
                         fold=_fold_facts(identity),
                         contains_retraction='RETRACT' in (config + outcome).upper(),
                         roots=_roots(directory, outcome, key), provenance=str(path), snr=None, width_ms=None))
    return sorted(rows, key=lambda r: (r['date'], r['id'] in LEADS_DATE), reverse=True), unreadable


def attempt_rows(wiki: Path | None = None, key: str = 'B0329') -> list[dict]:
    return ledger_rows(wiki, key)[0]


def _expand_braces(token: str) -> list[str]:
    """Shell-style {a,b} expansion, e.g. name.{png,log} or dir/{a.png,b.png}."""
    match = re.search(r'\{([^{}]*)\}', token)
    if not match:
        return [token]
    prefix, suffix = token[:match.start()], token[match.end():]
    out = []
    for alt in match.group(1).split(','):
        out.extend(_expand_braces(prefix + alt + suffix))
    return out


def referenced_pngs(text: str) -> list[str]:
    """Basenames of every backticked .png reference, in order of appearance."""
    names, seen = [], set()
    for token in re.findall(r'`([^`]+)`', text):
        for expanded in _expand_braces(token):
            if expanded.lower().endswith('.png'):
                name = Path(expanded).name
                if name not in seen:
                    names.append(name)
                    seen.add(name)
    return names


def images_for(row: dict, wiki: Path | None = None) -> tuple[list[Path], bool]:
    """At most two directory levels under ledger roots, never raw data trees."""
    roots = [Path(p) for p in row['roots']]
    wiki = site_path('wiki_dir', override=wiki)
    evidence = wiki / 'evidence' / row['date'][:10]
    if evidence.is_dir():
        roots.append(evidence)
    result, seen, inspected = [], set(), 0
    preferred = Path(HEADLINE_PDMP.get(row.get('id')) or '').name
    for root in roots:
        if not root.is_dir() or root.is_symlink():
            continue
        queue = [(root, 0)]
        while queue:
            directory, depth = queue.pop(0)
            try:
                entries = directory.iterdir()
                for path in entries:
                    inspected += 1
                    if inspected > MAX_ENTRIES or len(result) >= MAX_IMAGES:
                        return sorted(result), True
                    if path.is_symlink():
                        continue
                    if path.is_file() and path.suffix.lower() == '.png' and ('pdmp' in path.name.lower() or 'fold' in path.name.lower() or path.name == preferred):
                        resolved = path.resolve()
                        if resolved not in seen and path.stat().st_size <= 30_000_000:
                            result.append(resolved)
                            seen.add(resolved)
                    elif depth < 2 and path.is_dir() and path.name.lower() not in {'fil', 'raw', 'dumps', 'work', 'foldkit'}:
                        queue.append((path, depth + 1))
            except OSError:
                continue
    return sorted(result), False


def source_history(query: str, wiki: Path | None = None) -> dict:
    key = source_key(query.strip() or 'B0329')
    if key is None:
        return {'sources': [], 'state': 'no_match'}
    wiki = site_path('wiki_dir', override=wiki)
    attempts, unreadable = ledger_rows(wiki, key)
    for row in attempts:
        images, partial = images_for(row, wiki)
        row['artifacts'] = [dict(id=hashlib.sha256(str(p).encode()).hexdigest()[:20], name=p.name,
                                 url=f"/api/sources/{key}/attempts/{row['id']}/artifacts/{hashlib.sha256(str(p).encode()).hexdigest()[:20]}") for p in images]
        if row['id'] in HEADLINE_PDMP:
            preferred = HEADLINE_PDMP[row['id']]
            row['headline_artifact'] = next((a for a, p in zip(row['artifacts'], images)
                                            if preferred and str(p).endswith('/' + preferred)), None)
            row['headline_selection'] = 'reviewed_pdmp'
        row['artifact_scan_partial'] = partial
        row['evidence_note'] = 'Saved files associated by ledger directory, not newly validated detections. Full recorded S/N, width and qualifications remain in outcome text.'
    _promote_headline_artifacts(attempts)
    for row in attempts:
        if 'headline_artifact' not in row:
            row['headline_artifact'] = next(iter(row['artifacts']), None)
        headline = row['headline_artifact']
        if headline:
            row['artifacts'].sort(key=lambda a: a['url'] != headline['url'])
            row['headline_from_ledger'] = headline['name'] in referenced_pngs(row['outcome'] + row['directory'])
    return {'state': 'ready' if attempts else 'unavailable',
            'sources': [{'key': key, 'name': PULSARS[key][0], 'attempts': attempts,
                         'unreadable_rows': unreadable}],
            'provenance': str(wiki / 'detections.md'),
            'note': 'All canonical attempt rows, including non-detections and retractions. Artifact discovery is bounded; missing plots do not erase an attempt.'}


def _promote_headline_artifacts(rows: list[dict]) -> None:
    """Put the ledger-named plot first; borrow it from a same-date row if this
    row's own scan missed it. Never invents plots, only reorders/borrows."""
    for row in rows:
        refs = referenced_pngs(row['outcome']) + referenced_pngs(row['directory'])
        by_name = {a['name']: a for a in row['artifacts']}
        ordered, placed = [], set()
        for name in refs:
            if name in placed:
                continue
            match = by_name.get(name)
            if match is None:
                same_date = row['date'][:10]
                for other in rows:
                    if other is row or other['date'][:10] != same_date:
                        continue
                    match = next((a for a in other['artifacts'] if a['name'] == name), None)
                    if match is not None:
                        break
            if match is not None:
                ordered.append(match)
                placed.add(name)
        for a in row['artifacts']:
            if a['name'] not in placed:
                ordered.append(a)
        row['artifacts'] = ordered
        row['headline_from_ledger'] = bool(ordered) and ordered[0]['name'] in placed


def build_router(wiki: Path | None = None) -> APIRouter:
    router = APIRouter()

    @router.get('/api/sources')
    def sources(request: Request, q: str = Query('B0329', max_length=80)):
        from . import source_transits
        name = None if source_key(q) else source_transits.source_key(q)
        if name:
            return source_transits.catalog(request.app.state.settings, request.app.state.reader, name)
        # Folds from before this date are of the array as it was before its last rebuild.
        rebuilt = rowmap.rebuild_ts(getattr(request.app.state, 'settings', None))
        since = None if rebuilt is None else datetime.fromtimestamp(rebuilt, timezone.utc).date().isoformat()
        return source_history(q, wiki) | {'array_since': since}

    @router.get('/api/sources/transits/{source}/{day}')
    def transit(request: Request, source: str, day: str, calibration_id: str = Query(..., pattern=r'^[0-9a-f]{32}$')):
        from .source_transits import saved_figure
        return Response(saved_figure(request.app.state.settings, source, day, calibration_id), media_type='application/json')

    @router.get('/api/sources/transits/files/{key}/{name}')
    def transit_file(request: Request, key: str, name: str):
        from .source_transits import saved_file
        return saved_file(request.app.state.settings, key, name)

    @router.get('/api/sources/{key}/attempts/{attempt_id}/artifacts/{artifact_id}')
    def artifact(key: str, attempt_id: str, artifact_id: str):
        rows = attempt_rows(wiki, key) if key in PULSARS else []
        row = next((r for r in rows if r['id'] == attempt_id), None)
        if row:
            for path in images_for(row, wiki)[0]:
                if hashlib.sha256(str(path).encode()).hexdigest()[:20] == artifact_id:
                    return FileResponse(path, media_type='image/png', filename=path.name,
                                        content_disposition_type='inline')
        raise HTTPException(404, 'Saved plot unavailable')
    return router
