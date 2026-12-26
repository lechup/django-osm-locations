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

#: A town that is missing under its name may be in the pack under a longer
#: one -- Caravaca de la Cruz, Stutzheim-Offenheim, Brick Township -- or it
#: may be lost while a place named after it stays: Ljungby kommun, Komorów-
#: Wieś, Jastrząb Rozparcelowany. No list of words tells the two apart, so
#: such a place does not make the town found: it is noted beside the town
#: missing (``longer_name``), for whoever reads the list. The rules below
#: keep that note from naming what is plainly another place.

#: Below how many people a longer name is noted: a city missing is said as it
#: is, as more of its parts are named after it than DIVISIONS can tell.
PART_MAX_POP = 50000

#: How near a place under a longer name has to be to be noted: a namesake
#: 5 km off may be the town drawn elsewhere, a longer name there is another
#: place -- Waipio Acres beside Waipio. Inside the box of its border, the
#: place's centre has to be as near as a namesake's.
PART_KM = 1.0

#: The indices a longer name is noted from: a municipality named after the
#: town and others (Argyll and Bute, Rhondda Cynon Taf) is not the town.
PART_INDICES = {'places', 'place-subareas'}

QUALIFIER = re.compile(r'\s*\(.*$|\s*/.*$|\s+(?:an|am|bei|im|in|ob|vor|auf|unter)\s.*$|\s+[abiov]\.\s?(?:d\.)?\s?\S.*$',
                       re.IGNORECASE)


def fold(s, apostrophe=''):
    s = unicodedata.normalize('NFKD', (s or '').casefold())
    s = APOSTROPHES.sub(apostrophe, ''.join(c for c in s if not unicodedata.combining(c)).translate(LETTERS))
    return ' '.join(SAINTS.get(w, w) for w in re.sub(r'[\s\-–—/,.()]+', ' ', s).split())


def folds(s):
    """A name folded, its apostrophes dropped and as spaces: Sant'Agata is Santagata and Sant Agata."""
    return {fold(s), fold(s, ' ')}


def _folded(words):
    return {fold(w) for w in words.split()}


#: The same name with an article or without: O Porto do Son is Porto do Son,
#: El Altet l'Altet.
LEADING_ARTICLES = _folded('o a os as el la los las l le les il lo the es sa els de het t')


def same_names(keys):
    """
    Folded names, and the same names written otherwise: their words
    together (Torredelcampo is Torre del Campo, Röchlinghöhe Röchling-Höhe)
    and without a leading article.
    """
    names = set(keys)
    for k in keys:
        words = k.split()
        if len(words) > 1 and words[0] in LEADING_ARTICLES:
            names.add(' '.join(words[1:]))
    return names | {''.join(n.split()) for n in names}


#: Words that make another place of a name, before it or after: East Hanover
#: is not Hanover, nor Wola Wielka Wola, Stara Kiszewa Kiszewa, or Elkins
#: Park Gardens Elkins Park.
MODIFIERS = _folded('''
    new old little great upper lower north south east west mid lake mount port fort
    heights acres estates park gardens manor hills beach center centre
    key island isle bay valley creek springs point ridge woods terrace meadows landing junction station
    neu alt ober unter nieder klein groß nord süd ost mittel hinter vorder mitte zentrum
    nowy nowa nowe stary stara stare mały mała małe wielki wielka wielkie duży duża duże
    górny górna górne dolny dolna dolne wyżni wyżna wyżne niżni niżna niżne
    nový nová nové starý stará staré velký velká velké malý malá malé horní dolní horný horná dolný dolná střed
    novi nova novo stari staro veliki velika veliko mali malo gornji gornja gornje donji donja donje
    nouveau nouvelle neuf neuve vieux vieille grand grande petit petite haut haute bas basse ouest
    nuevo nueva viejo vieja alto alta bajo baja chico chica arriba abajo
    novo velho velha baixo baixa cima
    nuovo nuova vecchio vecchia basso bassa piccolo piccola superiore inferiore sopra sotto
    nieuw nieuwe oud oude groot grote noord zuid oost boven beneden
    ny nya nye gamla gamle stora store stor lilla lille norra södra östra västra övre nedre sør vest
    yeni eski büyük küçük yukarı aşağı orta
    új nagy kis felső alsó
    sus jos
    ano kato nea neo neos palaio palaia megalo megali mikro mikri
    άνω κάτω νέα νέο νέος παλαιό παλαιά μεγάλο μεγάλη μικρό μικρή
    нова нови нове ново новий новый стара стари старе старо старий старый
    велика велики велике велико великий мала мали мале мало малий малый
    горни горна горње горња долни долна доње доња верхній верхний нижній нижний
''')

#: Words after a name that make a part of the place of it: Budapest I.
#: kerület, Brno-střed, Lobeda-Altstadt. Before it they do not: Quartier de
#: la Gare is the Gare of GeoNames.
DIVISIONS = _folded('''
    district arrondissement kerület bezirk stadtbezirk stadtteil ortsteil altstadt innenstadt stadt
    sector sektor dzielnica obvod čtvrť quartier quartiere centro downtown rayon район округ
''')

#: Words a part of a name cannot be made of alone: O Porto do Son gives
#: Porto do Son, not O; Los Angeles, LA in GeoNames, is no La Puente.
ARTICLES = _folded('''
    a o os as el la los las l le les il lo gli the es sa els en
    de di da do du des del della dello delle dei degli dos das d al au aux y e i et and und of
    st ste san santa santo sant são sv sveti sveta
''')

#: Words after which what follows is another place, or a river: Metz of
#: Montigny-lès-Metz, Gusen of St. Georgen an der Gusen, Thames of Kingston
#: upon Thames.
NEAR = _folded('lès lez près sur sous upon on an am der bei beim ob aan bij by nad pod pri near sobre')

ROMAN = {'ii', 'iii', 'iv', 'vi', 'vii', 'viii', 'ix', 'xi', 'xii'}


def _another_place(words, after=False):
    """
    Whether words cut off a name make another place of what is left: a
    modifier, a number, or ``after`` it a division of the place.
    """
    return any(w in MODIFIERS or w in ROMAN or (after and w in DIVISIONS) or any(c.isdigit() for c in w)
               for w in words)


def _says_something(part):
    """Whether a part of a name names anything: three letters or more, not articles or modifiers alone."""
    return len(part.replace(' ', '')) >= 3 and not set(part.split()) <= ARTICLES | MODIFIERS


def name_parts(key):
    """
    The names of a folded name a missing town may be under in it, its first
    or last words -- Caravaca of Caravaca de la Cruz, Offenheim of
    Stutzheim-Offenheim -- unless the words cut off make another place of it
    (East Hanover, Wola Wielka, Praha 1, Brno-střed) or the last come after
    a word of NEAR.
    """
    words = key.split()
    parts = set()
    for i in range(1, len(words)):
        head, tail = words[:i], words[i:]
        if not _another_place(tail, after=True):
            parts.add(' '.join(head))
        if not _another_place(head) and head[-1] not in NEAR:
            parts.add(' '.join(tail))
    return {p for p in parts if _says_something(p)}


def km(lat1, lon1, lat2, lon2):
    return math.hypot((lat1 - lat2) * 111.2, (lon1 - lon2) * 111.2 * math.cos(math.radians((lat1 + lat2) / 2)))


def load_geonames(lines, min_pop=MIN_POP):
    """(country, admin1 or None) -> the populated places of ``lines``, a cities500.txt."""
    geo = collections.defaultdict(list)
    for line in lines:
        f = line.rstrip('\n').split('\t')
        if f[7] not in CODES or int(f[14] or 0) < min_pop:
            continue
        names = folds(f[1]) | folds(f[2]) | {n for a in f[3].split(',') if a for n in folds(a)}
        row = {'id': f[0], 'name': f[1], 'names': same_names(names),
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
        keys = folds(d['name']) | {n for v in (d.get('names') or {}).values() for n in folds(v)}
        # the official name says more than the one GeoNames has: Singen (Hohentwiel),
        # Weiden in der Oberpfalz, Auerbach/Vogtland, Schwarzenbach a.d.Saale, Bad Kötzting
        keys |= folds(QUALIFIER.sub('', d['name'])) - {''}
        keys |= {k[4:] for k in folds(d['name']) if k.startswith('bad ')}
        for k in list(keys):
            keys |= {p.strip() for p in re.split(r' - | / |/', k) if p.strip()}
        keys = same_names(keys)
        for k in keys:
            by_name[k].append(d)
        if d.get('index') in PART_INDICES:
            for k in {p for k in keys for p in name_parts(k)}:
                by_part[k].append(d)
    counts, missing = collections.Counter(), []
    for r in rows:
        lim = 10.0 if r['pop'] >= 10000 else 5.0
        best = _nearest(r, r['names'], by_name)
        if best and best[0] <= lim:
            d = best[1]
            kind = 'subarea' if d['index'] == 'place-subareas' else ('border' if (d.get('area') or 0) > 0 else 'point')
            counts[kind] += 1
            continue
        counts['missing'] += 1
        longer = None
        if r['pop'] < PART_MAX_POP:
            longer = _nearest(r, {n for n in r['names'] if _says_something(n)}, by_part, box_km=lim)
            if longer and longer[0] <= PART_KM:
                counts['under_longer_name'] += 1
            else:
                longer = None
        missing.append({'name': r['name'], 'pop': r['pop'], 'code': r['code'], 'lat': r['lat'], 'lon': r['lon'],
                        'namesake_km': round(best[0], 1) if best else None,
                        'namesake': best and best[1]['slug'],
                        'namesake_border': bool(best and (best[1].get('area') or 0) > 0),
                        'longer_name': longer and longer[1]['slug'],
                        'longer_name_km': round(longer[0], 1) if longer else None})
    missing.sort(key=lambda m: -m['pop'])
    return {'towns': len(rows), **counts, 'missing_list': missing}


def _nearest(row, names, by_key, box_km=None):
    """
    (km, doc) of the doc under one of ``names`` nearest the town: 0 inside its
    border's box -- with ``box_km``, only where its centre is that near too.
    """
    best = None
    for n in names:
        for d in by_key.get(n, []):
            b, c = d.get('bbox') or [], d.get('center')
            x = km(row['lat'], row['lon'], c['lat'], c['lon']) if c else None
            if (len(b) == 4 and (d.get('area') or 0) > 0 and b[0] <= row['lon'] <= b[2] and b[1] <= row['lat'] <= b[3]
                    and (box_km is None or (x is not None and x <= box_km))):
                x = 0.0
            if x is None:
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
