"""
Is a re-imported pack fit to publish without asking? The new pack against
the old one, each restored from dist and checked by the same code.

Every reason to hold is written down. The two packs are asked the same
questions where they can be (see samples), and the comparisons are of rates,
with a margin, except in the areas whose questions do not depend on the
sample, where any new failure among the questions both were asked holds.

The check directory holds what the checks wrote: ``documents-old.json`` and
``documents-new.json`` (each index's documents, see documents), else
``load-old.txt`` and ``load-new.txt`` (the indexes and their counts after
each restore),
``geonames.json``, ``api-old.jsonl`` and ``api-new.jsonl``,
``search-old.jsonl`` and ``search-new.jsonl``, and ``coverage-<iso>.json``.
These rules are those of judge.py beside the run, as they stood with 0.4.8.
"""
import collections
import json
import re

from . import documents as documents_check
from . import geonames as geo_check

#: areas whose questions do not depend on the sample: any new failure is real,
#: among the questions both packs were asked. ``known`` is the questions
#: written out by hand (known.py), which a pack failing before may fail still.
FIXED_AREAS = {'country', 'cities', 'errors', 'filters', 'known', 'listing', 'order', 'paging'}

#: An index that lost more than this share of its documents holds.
INDEX_KEPT = 0.97
#: GeoNames' towns found may fall by this many points.
GEONAMES_FOUND_SLACK = 0.5
#: API failures may rise by this many, or this share of the questions judged.
API_FAILS_SLACK, API_FAILS_SHARE = 2, 0.01
#: A search check of fewer queries than this is not compared.
SEARCH_LEAST = 20
#: The searches found first may fall by this many points, and in the first 20 by that many.
SEARCH_FIRST_SLACK, SEARCH_TOP20_SLACK = 3, 2
#: Regions and municipalities have to cover this share of the country before
#: it is published (the rule since 2026-12-04), as locations_check_coverage
#: measured it after the clip. Lakes in no municipality are taken off the country.
COVERAGE_REQUIRED = 99.5


def lines(path):
    try:
        return [json.loads(line) for line in open(path, encoding='utf-8')]
    except FileNotFoundError:
        return None


def counts(path, iso, prefix='locations'):
    """
    index -> docs.count, from the _cat/indices table written after a restore.
    A table that is not there is an error, as it was: the pack did not restore.
    """
    out = {}
    with open(path) as f:
        for line in f:
            m = re.match(re.escape(prefix) + r'-(\S+?)-' + re.escape(iso) + r'-\d+\s+(\d+)', line.strip())
            if m:
                out[m.group(1)] = int(m.group(2))
    return out


def documents(here, iso):
    """
    (old, new): index -> documents, as the checks counted them while each pack
    was loaded. Where either pack's count is missing, both come from the
    restores' tables, so that like is compared with like; those count every
    nested ancestry entry as a document too.
    """
    d_old, d_new = documents_check.read(here, 'old'), documents_check.read(here, 'new')
    if d_old is not None and d_new is not None:
        return d_old, d_new
    return counts(here + '/load-old.txt', iso), counts(here + '/load-new.txt', iso)


def fails(rows):
    return collections.Counter(r['area'] for r in rows if r['ok'] is False)


def judged(rows):
    return sum(1 for r in rows if r['ok'] is not None)


def timed_out(rows):
    """The questions whose answer ran out of the API's time: not judged (api_check)."""
    return [r for r in rows if r.get('timed_out')]


def question(r):
    return r['area'], r['check'], r['q']


def rate(rows, top):
    return 100.0 * sum(1 for r in rows if r['rank'] and r['rank'] <= top) / (len(rows) or 1)


def coverage_report(here, iso):
    try:
        return json.load(open('%s/coverage-%s.json' % (here, iso)))
    except (FileNotFoundError, ValueError):
        return None


def geonames_report(here):
    with open(here + '/geonames.json', encoding='utf-8') as f:
        return json.load(f)


def judge(iso, old, new, here):
    """The verdict on ``new`` against ``old``: whether to publish, why not, and what was seen."""
    hold, notes = [], []

    # --- the restore, and nothing lost wholesale
    c_old, c_new = documents(here, iso)
    if not c_new:
        hold.append('the new pack did not restore')
    for index in sorted(set(c_old) | set(c_new)):
        a, b = c_old.get(index, 0), c_new.get(index, 0)
        notes.append('%s %d -> %d' % (index, a, b))
        if index not in c_new:
            hold.append('%s missing from the new pack' % index)
        elif a and b < INDEX_KEPT * a:
            hold.append('%s down %.1f%% (%d -> %d)' % (index, 100 - 100.0 * b / a, a, b))

    # --- GeoNames: towns found, and the mark of a town swallowed by a namesake
    geo = geonames_report(here)
    g_old, g_new = geo.get(old), geo.get(new)
    if not g_new:
        hold.append('no GeoNames result for the new pack')
    else:
        f_old, f_new = geo_check.found_pct(g_old), geo_check.found_pct(g_new)
        s_old, s_new = geo_check.swallowed(g_old), geo_check.swallowed(g_new)
        notes.append('GeoNames found %.1f%% -> %.1f%%, swallowed %d -> %d' % (f_old, f_new, s_old, s_new))
        if g_new['towns'] and f_new < f_old - GEONAMES_FOUND_SLACK:
            hold.append('GeoNames found down %.1f -> %.1f%%' % (f_old, f_new))
        if s_new > s_old and s_new > 1:
            hold.append('GeoNames swallowed up %d -> %d' % (s_old, s_new))

    # --- the API check
    a_old, a_new = lines(here + '/api-old.jsonl'), lines(here + '/api-new.jsonl')
    if not a_new:
        hold.append('no API check of the new pack')
    elif a_old:
        fo, fn = fails(a_old), fails(a_new)
        asked = judged(a_new)
        notes.append('API fails %d -> %d of %d' % (sum(fo.values()), sum(fn.values()), asked))
        slow = timed_out(a_new)
        if slow:
            notes.append('API timed out, not judged, %d -> %d: %s' % (
                len(timed_out(a_old)), len(slow), ', '.join('%s %s %r' % question(r) for r in slow[:5])))
        # A question one pack alone was asked has nothing to be compared with: the
        # cities' questions follow each pack's data, and es-2026-12-06 was held on
        # "Las Palmas", an English name the old pack did not have. It is noted.
        asked_old, asked_new = {question(r) for r in a_old}, {question(r) for r in a_new}
        fo_both = fails([r for r in a_old if question(r) in asked_new])
        fn_both = fails([r for r in a_new if question(r) in asked_old])
        # in a fixed order; a set's order changed from run to run
        for area in sorted(FIXED_AREAS):
            if fn_both[area] > fo_both[area]:
                hold.append('API %s fails %d -> %d' % (area, fo_both[area], fn_both[area]))
        unasked = [r for r in a_new if r['area'] in FIXED_AREAS and r['ok'] is False
                   and question(r) not in asked_old]
        if unasked:
            notes.append('API fails on questions new to this pack: ' + ', '.join(
                '%s %s %r' % question(r) for r in unasked[:5]))
        if sum(fn.values()) > sum(fo.values()) + max(API_FAILS_SLACK, API_FAILS_SHARE * asked):
            hold.append('API fails up %d -> %d' % (sum(fo.values()), sum(fn.values())))

    # --- the search check
    s_old, s_new = lines(here + '/search-old.jsonl'), lines(here + '/search-new.jsonl')
    if s_new is None:
        hold.append('no search check of the new pack')
    elif s_old and len(s_new) >= SEARCH_LEAST:
        r1o, r1n, r20o, r20n = rate(s_old, 1), rate(s_new, 1), rate(s_old, 20), rate(s_new, 20)
        notes.append('search first %.1f%% -> %.1f%%, top 20 %.1f%% -> %.1f%%' % (r1o, r1n, r20o, r20n))
        if r1n < r1o - SEARCH_FIRST_SLACK:
            hold.append('search first down %.1f -> %.1f%%' % (r1o, r1n))
        if r20n < r20o - SEARCH_TOP20_SLACK:
            hold.append('search top 20 down %.1f -> %.1f%%' % (r20o, r20n))

    # --- coverage: its regions and its municipalities have to cover the country
    cov = coverage_report(here, iso)
    if cov is None:
        hold.append('coverage not measured')
    else:
        for name, tier in cov['tiers'].items():
            if tier.get('none'):
                notes.append('%s: the country has none' % name)
            elif tier.get('coverage') is None:
                hold.append('no %s named' % name)
            else:
                notes.append('%s cover %.2f%%' % (name, tier['coverage']))
                if tier['coverage'] < COVERAGE_REQUIRED:
                    gaps = ', '.join('%s %.0f km2' % ((g['inside'] or 'nothing').split(' (')[0],
                                                       g['km2'] - g['water_km2'])
                                     for g in tier['gaps'][:3])
                    hold.append('%s cover %.2f%% (%s)' % (name, tier['coverage'], gaps))

    return {'iso': iso, 'old': old, 'new': new, 'publish': not hold, 'hold': hold, 'notes': notes}


def verdict_line(verdict):
    """What a build's log says of it: PUBLISH or HOLD, and why."""
    return ('PUBLISH ' if verdict['publish'] else 'HOLD ') + verdict['new'] + ': ' + '; '.join(
        verdict['hold'] or verdict['notes'])
