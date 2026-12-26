"""
Each pack against GeoNames: is every populated place of 1,000 people or more
there, under its name, where GeoNames puts it? A missing one with a namesake
in the pack some way off is the mark of a place merged into another.

The packs are read as ``locations_dump_pack`` writes them, one gzipped JSON
lines file per pack, ``<pack>.jsonl.gz``; GeoNames from its ``cities500.txt``.
Run by ``locations_check_geonames``; it was ``geonames_check.py`` beside the
run.
"""
import collections
import glob
import gzip
import json
import math
import os
import re
import unicodedata

CODES = {'PPL', 'PPLA', 'PPLA2', 'PPLA3', 'PPLA4', 'PPLA5', 'PPLC', 'PPLG', 'PPLL', 'PPLS', 'PPLF', 'PPLR'}
TERRITORIES = {'pr', 'vi', 'gu', 'as', 'mp'}
MIN_POP = 1000

#: How near a namesake has to be for a missing town to count as swallowed by it.
SWALLOWED_KM = 40

#: Letters NFKD does not take apart: Le Rœulx is Le Roeulx.
LETTERS = str.maketrans({'ł': 'l', 'ß': 'ss', 'œ': 'oe', 'æ': 'ae', 'ø': 'o', 'đ': 'd', 'ı': 'i', 'ħ': 'h'})

#: Shepherd's Bush is Shepherds Bush, not Shepherd s Bush.
APOSTROPHES = re.compile(r"['\u2019\u02bc\u2018`]")

#: A word written two ways: St. Georgen is Sankt Georgen, St-Paul Saint-Paul.
SAINTS = {'sankt': 'st', 'saint': 'st', 'sainte': 'ste'}

#: How near a town has to be to a place under a longer name, or inside its
#: border's box, to be taken for it: a namesake 5 km off may be the town
#: drawn elsewhere, a longer name there is another place -- Waipio Acres
#: beside Waipio.
PART_KM = 1.0

#: Words before a name that make another place of it: East Hanover is not
#: Hanover, nor Little Kohler Kohler.
MODIFIERS = {'new', 'old', 'little', 'great', 'upper', 'lower', 'north', 'south', 'east', 'west', 'lake',
             'neu', 'alt', 'ober', 'unter', 'nieder', 'klein', 'gross', 'stary', 'nowy', 'maly', 'wielki',
             'gorny', 'dolny', 'oud', 'oude', 'nieuw', 'vieux', 'nouveau'}

#: The indices a town may be under a longer name in: a municipality named
#: after it and others (Argyll and Bute, Rhondda Cynon Taf) is not the town.
PART_INDICES = {'places', 'place-subareas'}

QUALIFIER = re.compile(r'\s*\(.*$|\s*/.*$|\s+(?:an|am|bei|im|in|ob|vor|auf|unter)\s.*$|\s+[abiov]\.\s?(?:d\.)?\s?\S.*$',
                       re.IGNORECASE)


def fold(s):
    s = unicodedata.normalize('NFKD', (s or '').casefold())
    s = APOSTROPHES.sub('', ''.join(c for c in s if not unicodedata.combining(c)).translate(LETTERS))
    return ' '.join(SAINTS.get(w, w) for w in re.sub(r'[\s\-–—/,.()]+', ' ', s).split())


def name_parts(key):
    """
    The forms of a folded name a town of GeoNames may be under in it: its
    first or last words -- Caravaca of Caravaca de la Cruz, Porto do Son of
    O Porto do Son, Offenheim of Stutzheim-Offenheim, but not Hanover of
    East Hanover (MODIFIERS) -- and its words written together, Röchlinghöhe
    of Röchling-Höhe.
    """
    words = key.split()
    return ({' '.join(words[:i]) for i in range(1, len(words))}
            | {' '.join(words[i:]) for i in range(1, len(words)) if not set(words[:i]) <= MODIFIERS}
            | {''.join(words)})


def km(lat1, lon1, lat2, lon2):
    return math.hypot((lat1 - lat2) * 111.2, (lon1 - lon2) * 111.2 * math.cos(math.radians((lat1 + lat2) / 2)))


def load_geonames(lines, min_pop=MIN_POP):
    """(country, admin1 or None) -> the populated places of ``lines``, a cities500.txt."""
    geo = collections.defaultdict(list)
    for line in lines:
        f = line.rstrip('\n').split('\t')
        if f[7] not in CODES or int(f[14] or 0) < min_pop:
            continue
        row = {'id': f[0], 'name': f[1], 'names': {fold(f[1]), fold(f[2])} | {fold(a) for a in f[3].split(',') if a},
               'lat': float(f[4]), 'lon': float(f[5]), 'code': f[7], 'pop': int(f[14])}
        geo[(f[8], None)].append(row)
        geo[(f[8], f[10])].append(row)
    return geo


def rows_for(geo, pack):
    iso = re.sub(r'-\d{4}-\d{2}-\d{2}$', '', pack)
    if iso.startswith('us-'):
        state = iso[3:]
        return geo[(state.upper(), None)] if state in TERRITORIES else geo[('US', state.upper())]
    return geo[({'uk': 'GB'}.get(iso, iso.upper()), None)]


def check(rows, docs):
    """Each town of ``rows`` found among ``docs`` or not: the counts, and the ones missing."""
    by_name, by_part = collections.defaultdict(list), collections.defaultdict(list)
    for d in docs:
        keys = {fold(d['name'])} | {fold(v) for v in (d.get('names') or {}).values()}
        # the official name says more than the one GeoNames has: Singen (Hohentwiel),
        # Weiden in der Oberpfalz, Auerbach/Vogtland, Schwarzenbach a.d.Saale, Bad Kötzting
        keys |= {fold(QUALIFIER.sub('', d['name']))} - {''}
        if fold(d['name']).startswith('bad '):
            keys.add(fold(d['name'])[4:])
        for k in list(keys):
            keys |= {p.strip() for p in re.split(r' - | / |/', k) if p.strip()}
        for k in keys:
            by_name[k].append(d)
        if d.get('index') in PART_INDICES:
            # its own name too: Röchling-Höhe written together is it
            for k in {p for k in keys for p in name_parts(k)}:
                by_part[k].append(d)
    counts, missing = collections.Counter(), []
    for r in rows:
        lim = 10.0 if r['pop'] >= 10000 else 5.0
        best = _nearest(r, r['names'], by_name)
        # under a longer name, or its words together; a namesake, if missing, is one of the same name
        found = best if best and best[0] <= lim else _nearest(r, r['names'] | {''.join(n.split()) for n in r['names']},
                                                              by_part)
        if found and found[0] <= (lim if found is best else PART_KM):
            d = found[1]
            kind = 'subarea' if d['index'] == 'place-subareas' else ('border' if (d.get('area') or 0) > 0 else 'point')
            counts[kind] += 1
            if found is not best:
                counts['by_name_part'] += 1
        else:
            counts['missing'] += 1
            missing.append({'name': r['name'], 'pop': r['pop'], 'code': r['code'], 'lat': r['lat'], 'lon': r['lon'],
                            'namesake_km': round(best[0], 1) if best else None,
                            'namesake': best and best[1]['slug'],
                            'namesake_border': bool(best and (best[1].get('area') or 0) > 0)})
    missing.sort(key=lambda m: -m['pop'])
    return {'towns': len(rows), **counts, 'missing_list': missing}


def _nearest(row, names, by_key):
    """(km, doc) of the doc under one of ``names`` nearest the town: 0 inside its border's box."""
    best = None
    for n in names:
        for d in by_key.get(n, []):
            b, c = d.get('bbox') or [], d.get('center')
            if len(b) == 4 and (d.get('area') or 0) > 0 and b[0] <= row['lon'] <= b[2] and b[1] <= row['lat'] <= b[3]:
                x = 0.0
            elif c:
                x = km(row['lat'], row['lon'], c['lat'], c['lon'])
            else:
                continue
            if best is None or x < best[0]:
                best = (x, d)
    return best


def found_pct(result):
    """The share of GeoNames' towns found, as the judge reads it."""
    return 100.0 * (result['towns'] - result.get('missing', 0)) / (result['towns'] or 1)


def swallowed(result):
    """The towns missing with a namesake within SWALLOWED_KM: merged into it, most likely."""
    return sum(1 for m in result['missing_list']
               if m['namesake_km'] is not None and m['namesake_km'] <= SWALLOWED_KM)


def summary_line(pack, result):
    missing = result['missing_list']
    tot = result['towns'] or 1
    return '{:16} towns {:6}  found {:5.1f}%  missing {:5}  (namesake within 40 km: {:4})  top: {}'.format(
        pack, result['towns'], 100 * (tot - result.get('missing', 0)) / tot, result.get('missing', 0),
        swallowed(result),
        ', '.join('{} {}{}'.format(m['name'], m['pop'], '' if m['namesake_km'] is None else ' @%skm' % m['namesake_km'])
                  for m in missing[:4]))


def check_dir(geo, packs_dir):
    """pack -> its result, for every ``<pack>.jsonl.gz`` in ``packs_dir``."""
    report = {}
    for path in sorted(glob.glob(os.path.join(packs_dir, '*.jsonl.gz'))):
        pack = os.path.basename(path)[:-len('.jsonl.gz')]
        with gzip.open(path, 'rt') as f:
            docs = [json.loads(line) for line in f]
        report[pack] = check(rows_for(geo, pack), docs)
    return report
