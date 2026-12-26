"""
What a pack measured, as ``quality.json``: the numbers its release carries and
the history of published packs keeps, so that a pack can be set beside the one
it replaced -- and beside any before it -- without the run's logs.

Schema 1::

    schema, pack, iso, data_as_of, built_with, commit
    counts          index -> documents, as the checks counted them (else the restore table)
    geonames        towns, found_pct, missing, swallowed, found_as, missing_largest
    api             asked, judged, fails, fails_by_area
    search          asked, first_pct, top20_pct, by_kind
    coverage        country_km2, outside, tiers: {regions, municipalities}
    timings         steps (seconds per step of the build), recalculate (per phase)
    compared_with   pack, counts, geonames, api, search, verdict, hold, notes,
                    published_on_users_word

Every part is None where it was not measured: a pack checked before coverage
was, or one whose old pack did not restore. ``published_on_users_word`` is
None until the publish says otherwise.
"""
import json
import re
from datetime import datetime

from . import documents
from . import geonames as geo_check
from . import judge as rules

SCHEMA = 1

#: How many of a tier's gaps, and of GeoNames' missing towns, are kept.
LISTED = 5

DATE = re.compile(r'-(\d{4}-\d{2}-\d{2})$')
STEP = re.compile(r'^=+ (.+?) (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) =+$')
TOOK = re.compile(r'^\s+(.+?) took (\d+):(\d{2}):(\d{2}(?:\.\d+)?)$')

#: The build's steps, as country-db.sh announces them, by their first word.
STEPS = {'creating': 'create', 'import': 'import', 'clip': 'clip', 'coverage': 'coverage',
         'recalculate': 'recalculate', 'opensearch': 'opensearch', 'reindex': 'reindex',
         'snapshot': 'snapshot', 'pack': 'pack', 'indexes': 'cleanup', 'done,': 'done'}


def pct(value):
    return None if value is None else round(value, 2)


def data_as_of(pack):
    found = DATE.search(pack or '')
    return found.group(1) if found else None


def geonames_part(result):
    if not result:
        return None
    return {
        'towns': result['towns'],
        'found_pct': pct(geo_check.found_pct(result)),
        'missing': result.get('missing', 0),
        'swallowed': geo_check.swallowed(result),
        'found_as': {kind: result.get(kind, 0) for kind in ('border', 'point', 'subarea')},
        # of the missing, those a place of a longer name is beside (geonames.name_parts)
        'missing_under_longer_name': result.get('under_longer_name', 0),
        'missing_largest': [{'name': m['name'], 'pop': m['pop'], 'namesake_km': m['namesake_km'],
                             'longer_name': m.get('longer_name')}
                            for m in result['missing_list'][:LISTED]],
    }


def api_part(rows):
    if rows is None:
        return None
    failed = rules.fails(rows)
    return {'asked': len(rows), 'judged': rules.judged(rows), 'fails': sum(failed.values()),
            'fails_by_area': dict(sorted(failed.items()))}


def search_rates(rows):
    return {'asked': len(rows),
            'first_pct': pct(rules.rate(rows, 1)) if rows else None,
            'top20_pct': pct(rules.rate(rows, 20)) if rows else None}


def search_part(rows):
    if rows is None:
        return None
    by_kind = {}
    for row in rows:
        by_kind.setdefault(row['kind'], []).append(row)
    return dict(search_rates(rows),
                by_kind={kind: search_rates(of) for kind, of in sorted(by_kind.items())})


def coverage_part(report):
    if report is None:
        return None
    return {
        'country_km2': report.get('country_km2'),
        'outside': report.get('outside') or [],
        'tiers': {name: {'levels': tier.get('levels'), 'none': tier.get('none'),
                         'coverage': tier.get('coverage'), 'gaps_km2': tier.get('gaps_km2'),
                         'water_km2': tier.get('water_km2'),
                         'gaps': [{'km2': g['km2'], 'water_km2': g.get('water_km2'), 'inside': g.get('inside')}
                                  for g in (tier.get('gaps') or [])[:LISTED]]}
                  for name, tier in report['tiers'].items()},
    }


def step_timings(path):
    """Seconds per step of the build, from the run log's banners; None without one."""
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            found = [(m.group(1), datetime.strptime(m.group(2), '%Y-%m-%d %H:%M:%S'))
                     for m in (STEP.match(line.strip()) for line in f) if m]
    except FileNotFoundError:
        return None
    steps = {}
    for (label, start), (_, end) in zip(found, found[1:]):
        name = STEPS.get(label.split()[0])
        if name:
            # the last attempt at a step, where a build was resumed
            steps[name] = int((end - start).total_seconds())
    return steps or None


def phase_timings(path):
    """Seconds per phase of the recalculation, from its log; None without one."""
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            found = [TOOK.match(line.rstrip('\n')) for line in f]
    except FileNotFoundError:
        return None
    phases = {m.group(1): round(int(m.group(2)) * 3600 + int(m.group(3)) * 60 + float(m.group(4)), 1)
              for m in found if m}
    return phases or None


def side(iso, pack, here, which, geonames=None):
    """What was measured of one pack: ``which`` is old or new, as the checks name their files."""
    # the documents as the checks counted them, where both packs' are there
    # (see judge.documents); else this pack's restore table, as before
    both = documents.read(here, 'old'), documents.read(here, 'new')
    try:
        counts = both[which == 'new'] if None not in both else rules.counts(
            '{}/load-{}.txt'.format(here, which), iso)
        counts = dict(sorted(counts.items()))
    except FileNotFoundError:
        counts = None
    return {
        'counts': counts,
        'geonames': geonames_part((geonames or {}).get(pack)),
        'api': api_part(rules.lines('{}/api-{}.jsonl'.format(here, which))),
        'search': search_part(rules.lines('{}/search-{}.jsonl'.format(here, which))),
    }


def build(iso, old, new, here, verdict, built_with=None, commit=None):
    """quality.json of ``new``, judged against ``old`` by ``verdict`` (see judge.judge)."""
    try:
        geonames = rules.geonames_report(here)
    except (FileNotFoundError, ValueError):
        geonames = {}
    steps = step_timings(here + '/run.log')
    phases = phase_timings('{}/recalculate-{}.log'.format(here, iso))
    quality = {'schema': SCHEMA, 'pack': new, 'iso': iso, 'data_as_of': data_as_of(new),
               'built_with': built_with, 'commit': commit}
    quality.update(side(iso, new, here, 'new', geonames))
    quality['coverage'] = coverage_part(rules.coverage_report(here, iso))
    quality['timings'] = {'steps': steps, 'recalculate': phases} if steps or phases else None
    quality['compared_with'] = dict(
        {'pack': old}, **side(iso, old, here, 'old', geonames),
        verdict='publish' if verdict['publish'] else 'hold',
        hold=list(verdict['hold']), notes=list(verdict['notes']),
        published_on_users_word=None)
    return quality


def write(quality, path):
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(quality, f, ensure_ascii=False, indent=1)
        f.write('\n')
