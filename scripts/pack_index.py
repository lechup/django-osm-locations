#!/usr/bin/env python3
"""
Which packs are published, and what built each one: an index of the
repository's pack releases, written as PACKS.md and packs.json.

Every pack is a release of its own, tagged <country>-<date>, and its release
says what built it twice over: the tag's target is the commit of the code
that made it, and the notes say which version is needed to load it. Spread
over a hundred releases, though, that answers nothing at a glance -- which
version built Poland, which packs a reader at 0.2.0 can load, which pack of
a country is the current one. This gathers it into one table.

    scripts/pack_index.py                # write PACKS.md and packs.json here
    scripts/pack_index.py --publish      # and put both on the `packs` release

`--publish` keeps one release, tagged `packs`, whose notes are the table and
whose assets are the two files; it is never marked latest. Needs the GitHub
CLI, `gh`, signed in.

A pack checked since 0.4.8 has its numbers on its release, `quality.json`
(see scripts/pack_quality.py): packs.json gives each pack a short `quality`
of them. And the `packs` release keeps `history.jsonl`, a line for every pack
it has ever listed, with its quality.json where it had one. A pack's release
is deleted when a newer one replaces it; its line stays, so the history holds
what every published pack measured. Lines are appended and never removed; a
line is only filled in where it had nothing, as when its numbers come later.

    scripts/pack_index.py --history-seed backfill.jsonl --publish   # lines to merge in first
    scripts/pack_index.py --backfill local/logs/<run> ... --backfill-out backfill.jsonl

`--backfill` writes history lines from the verdicts.jsonl and published.txt
that the runs before quality.json left, offline; nothing else is done.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone

REPO = 'lechup/django-osm-locations'
INDEX_TAG = 'packs'
QUALITY_ASSET = 'quality.json'
HISTORY_ASSET = 'history.jsonl'

#: pl-2026-11-17, a state's us-ca-2026-10-24
PACK_TAG = re.compile(r'^(?P<token>[a-z]+(?:-[a-z]+)*)-(?P<date>\d{4}-\d{2}-\d{2})$')
BUILT_WITH = re.compile(r'built with (?:django-osm-locations )?v?(\d+(?:\.\d+)+)', re.I)
LOADS_WITH = re.compile(r'needs django-osm-locations v?(\d+(?:\.\d+)+) or later', re.I)


def gh(*args):
    return subprocess.run(['gh', *args], capture_output=True, text=True, check=True).stdout


def fetch_releases(repo):
    out = gh('api', 'repos/{}/releases?per_page=100'.format(repo), '--paginate', '--jq', '.[]')
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def fetch_versions(repo):
    """The commit each version tag points at: what a pack's target commit is matched to."""
    out = gh('api', 'repos/{}/tags'.format(repo), '--paginate', '--jq',
             '.[] | select(.name | test("^v[0-9]")) | "\\(.commit.sha) \\(.name)"')
    found = {}
    for line in out.splitlines():
        sha, name = line.split()
        found[sha] = name[1:]
    return found


def parse_release(release, versions):
    """One pack release as a row of the index, or None for anything else."""
    tag = release.get('tag_name') or ''
    match = PACK_TAG.match(tag)
    if not match or release.get('draft'):
        return None
    body = release.get('body') or ''
    target = release.get('target_commitish') or ''
    built = versions.get(target)
    if not built:
        found = BUILT_WITH.search(body)
        built = found.group(1) if found else None
    loads = LOADS_WITH.search(body)
    parts = [a for a in release.get('assets') or [] if '.tar.gz.part' in a.get('name', '')]
    title = release.get('name') or ''
    return {
        'pack': tag,
        'token': match.group('token'),
        'name': title.split(' · ')[0] if ' · ' in title else match.group('token'),
        'data_as_of': match.group('date'),
        'built_with': built,
        'commit': target if re.fullmatch(r'[0-9a-f]{40}', target) else None,
        'loads_with': loads.group(1) if loads else None,
        'size': sum(a.get('size', 0) for a in parts),
        'parts': len(parts),
        'published_at': release.get('published_at'),
        'url': release.get('html_url'),
    }


def build(releases, versions):
    """Every pack, the newest of each country marked current and the rest pointed at it."""
    packs = [p for p in (parse_release(r, versions) for r in releases) if p]
    newest = {}
    for pack in packs:
        if pack['data_as_of'] > newest.get(pack['token'], {'data_as_of': ''})['data_as_of']:
            newest[pack['token']] = pack
    for pack in packs:
        current = newest[pack['token']]
        pack['current'] = pack is current
        pack['replaced_by'] = None if pack is current else current['pack']
    return sorted(packs, key=lambda p: (p['token'], p['data_as_of']), reverse=False)


def human(size):
    for unit, scale in (('GB', 1e9), ('MB', 1e6)):
        if size >= scale:
            return '{:.1f} {}'.format(size / scale, unit)
    return '{} B'.format(size)


def markdown(packs, generated):
    current = sorted((p for p in packs if p['current']), key=lambda p: p['name'].lower())
    older = sorted((p for p in packs if not p['current']), key=lambda p: (p['token'], p['data_as_of']))
    lines = [
        '# Published packs',
        '',
        'One release per pack, tagged `<country>-<date>`: the date is how old its OpenStreetMap '
        'data is. **Built with** is the version of django-osm-locations that made the pack (the '
        "release's target commit); **loads with** is the oldest version that can load it. From "
        '0.2.4 a pack also carries both inside it, and `locations_import_snapshot` checks them.',
        '',
        'Generated {} from the releases; `packs.json` beside it holds the same as data.'.format(generated),
        '',
        '| Country | Pack | Data as of | Built with | Loads with | Size | Parts |',
        '|---|---|---|---|---|---:|---:|',
    ]
    for p in current:
        lines.append('| {} | [{}]({}) | {} | {} | {} | {} | {} |'.format(
            p['name'], p['pack'], p['url'], p['data_as_of'], p['built_with'] or '?',
            '{} or later'.format(p['loads_with']) if p['loads_with'] else '?',
            human(p['size']), p['parts']))
    if older:
        lines += ['', '## Replaced', '',
                  'Still downloadable; a newer pack of the same country is above.', '',
                  '| Pack | Built with | Loads with | Replaced by |', '|---|---|---|---|']
        for p in older:
            lines.append('| [{}]({}) | {} | {} | {} |'.format(
                p['pack'], p['url'], p['built_with'] or '?',
                '{} or later'.format(p['loads_with']) if p['loads_with'] else '?', p['replaced_by']))
    return '\n'.join(lines) + '\n'


def publish(repo, md_path, json_path, history_path=None):
    exists = subprocess.run(['gh', 'release', 'view', INDEX_TAG, '-R', repo],
                            capture_output=True).returncode == 0
    if exists:
        gh('release', 'edit', INDEX_TAG, '-R', repo, '--notes-file', md_path)
    else:
        gh('release', 'create', INDEX_TAG, '-R', repo, '--title', 'Pack index',
           '--notes-file', md_path, '--latest=false')
    # the history first, alone: --clobber deletes an asset before it uploads
    # the new one, and an upload that fails after the others must not take
    # the only copy of the deleted packs' lines with it
    if history_path:
        gh('release', 'upload', INDEX_TAG, '-R', repo, '--clobber', history_path)
    gh('release', 'upload', INDEX_TAG, '-R', repo, '--clobber', md_path, json_path)


# --- quality and history


def asset_url(release, name):
    """Where an asset of the release is downloaded from, or None when it has none of the name."""
    for asset in (release or {}).get('assets') or []:
        if asset.get('name') == name:
            return asset.get('browser_download_url')
    return None


def fetch_url(url):
    """A public asset's text; the repository is public, so no token is needed."""
    with urllib.request.urlopen(url, timeout=120) as response:
        return response.read().decode('utf-8')


def _part(quality, *keys):
    for key in keys:
        if not isinstance(quality, dict):
            return None
        quality = quality.get(key)
    return quality


def quality_summary(quality):
    """The few numbers packs.json gives a pack, from its quality.json; None without one."""
    if not quality:
        return None
    tiers = _part(quality, 'coverage', 'tiers') or {}
    return {
        'verdict': _part(quality, 'compared_with', 'verdict'),
        'published_on_users_word': _part(quality, 'compared_with', 'published_on_users_word'),
        'geonames_found_pct': _part(quality, 'geonames', 'found_pct'),
        'geonames_swallowed': _part(quality, 'geonames', 'swallowed'),
        'api_fails': _part(quality, 'api', 'fails'),
        'api_judged': _part(quality, 'api', 'judged'),
        'search_first_pct': _part(quality, 'search', 'first_pct'),
        'search_top20_pct': _part(quality, 'search', 'top20_pct'),
        'regions_pct': _part(tiers, 'regions', 'coverage'),
        'municipalities_pct': _part(tiers, 'municipalities', 'coverage'),
    }


#: What a line of the history has, whatever it came from.
HISTORY_KEYS = ('pack', 'token', 'name', 'data_as_of', 'built_with', 'commit', 'loads_with',
                'published_at', 'published_local', 'published_note', 'url', 'source', 'quality')


def history_line(row, quality=None, source='release', **more):
    """A pack of the index as a line of the history; ``source`` says where its numbers came from."""
    line = dict.fromkeys(HISTORY_KEYS)
    line.update({key: row.get(key) for key in HISTORY_KEYS if key in row})
    line.update(more, source=source, quality=quality)
    return line


def merge_history(history, lines):
    """
    The history with ``lines`` in it: a pack it does not have is appended, and
    one it has is only filled in -- its numbers, where it had none, and any
    other field it had none of. Nothing is removed or overwritten.
    """
    by_pack = {line['pack']: line for line in history}
    for line in lines:
        have = by_pack.get(line['pack'])
        if have is None:
            history.append(dict(line))
            by_pack[line['pack']] = history[-1]
            continue
        if have.get('quality') is None and line.get('quality') is not None:
            have['quality'], have['source'] = line['quality'], line.get('source')
        for key, value in line.items():
            if have.get(key) is None and value is not None:
                have[key] = value
    return history


def read_history(text):
    return [json.loads(line) for line in (text or '').splitlines() if line.strip()]


def write_history(history, path):
    with open(path, 'w', encoding='utf-8') as f:
        for line in history:
            f.write(json.dumps(line, ensure_ascii=False) + '\n')


def gather_quality(packs, releases, fetch=fetch_url):
    """pack -> its quality.json, for the packs whose release has one. One that will not load is left out."""
    by_tag = {r.get('tag_name'): r for r in releases}
    found = {}
    for pack in packs:
        url = asset_url(by_tag.get(pack['pack']), QUALITY_ASSET)
        if not url:
            continue
        try:
            found[pack['pack']] = json.loads(fetch(url))
        except (OSError, ValueError) as error:
            print('{}: {} not read: {}'.format(pack['pack'], QUALITY_ASSET, error), file=sys.stderr)
    return found


class NoHistory(Exception):
    """The index release is there, and its history is not."""


def with_history(packs, releases, seed=(), fetch=fetch_url, new_history=False, local=()):
    """
    (packs with their quality summary, the history): the history on the index
    release, with ``seed`` and every pack listed now merged into it.

    ``local``, the copy this wrote last time, is merged in too: where the
    index release has no history -- an upload that failed after --clobber
    deleted it, or the release itself deleted -- it is where the history
    starts, and a line an upload never took up is in it alone. With
    neither, the index release there or not, it is NoHistory, unless
    ``seed`` holds a copy or ``new_history`` says to start one -- the first
    publication: a history of today's packs alone would lose every deleted
    pack's line, its only record.
    """
    index = next((r for r in releases if r.get('tag_name') == INDEX_TAG), None)
    url = asset_url(index, HISTORY_ASSET)
    # the first publication says so: an index release deleted or made again
    # looks the same, and today's packs alone are no history
    if url is None and not local and not seed and not new_history:
        raise NoHistory('{} has no {}, nor is there a copy here: pass --history-seed <a copy>, or '
                        '--new-history to start one'.format(
                            'the {} release'.format(INDEX_TAG) if index is not None else
                            'there is no {} release, so it'.format(INDEX_TAG), HISTORY_ASSET))
    history = read_history(fetch(url)) if url else []
    # and the copy here merged in, always: a line an upload never took up is in it alone
    merge_history(history, local)
    merge_history(history, seed)
    qualities = gather_quality(packs, releases, fetch)
    merge_history(history, [history_line(p, qualities.get(p['pack']),
                                         'quality.json' if p['pack'] in qualities else 'release')
                            for p in packs])
    known = {line['pack']: line.get('quality') for line in history}
    for pack in packs:
        pack['quality'] = quality_summary(qualities.get(pack['pack']) or known.get(pack['pack']))
    return packs, history


# --- the history before quality.json, from the runs' verdicts

#: "2026-12-05 13:51:34 cz-2026-12-05 published on the user's word (v0.4.5, ...)", as the
#: build logs wrote it: "the user" is the maintainer, who published a pack the checks held
PUBLISHED = re.compile(r'^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) (\S+) (published.*)$')
NOTE_COUNT = re.compile(r'^(\S+) (\d+) -> (\d+)$')
NOTE_GEONAMES = re.compile(r'^GeoNames found ([\d.]+)% -> ([\d.]+)%, swallowed (\d+) -> (\d+)$')
NOTE_API = re.compile(r'^API fails (\d+) -> (\d+) of (\d+)$')
NOTE_SEARCH = re.compile(r'^search first ([\d.]+)% -> ([\d.]+)%, top 20 ([\d.]+)% -> ([\d.]+)%$')
NOTE_COVER = re.compile(r'^(\w+) cover ([\d.]+)%$')
NOTE_NONE = re.compile(r'^(\w+): the country has none$')


def read_published(lines):
    """pack -> when, what was said, and whether it was the maintainer's word; the last line of a pack wins."""
    found = {}
    for line in lines:
        m = PUBLISHED.match(line.strip())
        if m:
            when, pack, note = m.groups()
            found[pack] = {'when': when, 'note': note,
                           'users_word': "user" in note or '(held' in note}
    return found


def parse_notes(notes):
    """(the new pack's numbers, the old one's, the coverage, the notes nothing was read from)."""
    new, old = {'counts': {}}, {'counts': {}}
    coverage, unread = {}, []
    for note in notes:
        m = NOTE_GEONAMES.match(note)
        if m:
            for side, found, swallowed in ((old, m.group(1), m.group(3)), (new, m.group(2), m.group(4))):
                side['geonames'] = {'towns': None, 'found_pct': float(found), 'missing': None,
                                    'swallowed': int(swallowed), 'found_as': None, 'missing_under_longer_name': None,
                                    'missing_largest': None}
            continue
        m = NOTE_API.match(note)
        if m:
            old['api'] = {'asked': None, 'judged': None, 'fails': int(m.group(1)), 'fails_by_area': None}
            new['api'] = {'asked': None, 'judged': int(m.group(3)), 'fails': int(m.group(2)),
                          'fails_by_area': None}
            continue
        m = NOTE_SEARCH.match(note)
        if m:
            old['search'] = {'asked': None, 'first_pct': float(m.group(1)), 'top20_pct': float(m.group(3)),
                             'by_kind': None}
            new['search'] = {'asked': None, 'first_pct': float(m.group(2)), 'top20_pct': float(m.group(4)),
                             'by_kind': None}
            continue
        m = NOTE_COVER.match(note) or NOTE_NONE.match(note)
        if m:
            none = m.re is NOTE_NONE
            coverage[m.group(1)] = {'levels': None, 'none': none,
                                    'coverage': None if none else float(m.group(2)),
                                    'gaps_km2': None, 'water_km2': None, 'gaps': None}
            continue
        m = NOTE_COUNT.match(note)
        if m:
            old['counts'][m.group(1)] = int(m.group(2))
            new['counts'][m.group(1)] = int(m.group(3))
            continue
        unread.append(note)
    return new, old, coverage, unread


def quality_from_verdict(verdict, users_word=None):
    """A verdict of the runs before quality.json, as much of one as its notes say; schema 1."""
    new, old, coverage, _ = parse_notes(verdict.get('notes') or [])
    match = PACK_TAG.match(verdict['new'])
    blank = {'counts': None, 'geonames': None, 'api': None, 'search': None}
    return {
        'schema': 1, 'pack': verdict['new'], 'iso': verdict['iso'],
        'data_as_of': match.group('date') if match else None, 'built_with': None, 'commit': None,
        **dict(blank, **{k: v for k, v in new.items() if v}),
        'coverage': {'country_km2': None, 'outside': None, 'tiers': coverage} if coverage else None,
        'timings': None,
        'compared_with': {
            'pack': verdict.get('old'), **dict(blank, **{k: v for k, v in old.items() if v}),
            'verdict': 'publish' if verdict.get('publish') else 'hold',
            'hold': list(verdict.get('hold') or []), 'notes': list(verdict.get('notes') or []),
            'published_on_users_word': users_word,
        },
    }


def backfill(run_dirs, held=False):
    """
    History lines from the runs' verdicts.jsonl and published.txt: one per pack
    published, its last verdict -- or every pack judged, with ``held``.
    (lines, the notes nothing was read from).
    """
    verdicts, published = {}, {}
    for run in run_dirs:
        path = os.path.join(run, 'published.txt')
        if os.path.exists(path):
            with open(path, encoding='utf-8') as f:
                published.update(read_published(f))
        path = os.path.join(run, 'verdicts.jsonl')
        if os.path.exists(path):
            with open(path, encoding='utf-8') as f:
                for line in f:
                    if line.strip():
                        verdict = json.loads(line)
                        verdicts.pop(verdict['new'], None)   # the last verdict, in the order judged
                        verdicts[verdict['new']] = verdict
    lines, unread = [], []
    for pack, verdict in verdicts.items():
        seen = published.get(pack)
        if not seen and not held:
            continue
        unread.extend(parse_notes(verdict.get('notes') or [])[3])
        match = PACK_TAG.match(pack)
        # the judge's word, unless it held the pack and the maintainer published it
        users_word = None if not seen else (False if verdict.get('publish') else seen['users_word'])
        quality = quality_from_verdict(verdict, users_word=users_word)
        lines.append(history_line(
            {'pack': pack, 'token': match.group('token') if match else verdict['iso'],
             'data_as_of': match.group('date') if match else None},
            quality, 'verdicts.jsonl',
            published_local=seen and seen['when'], published_note=seen and seen['note']))
    return lines, unread


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--repo', default=REPO)
    parser.add_argument('--out-dir', default='.')
    parser.add_argument('--publish', action='store_true')
    parser.add_argument('--history-seed', action='append', default=[],
                        help='history lines to merge in before the packs listed now')
    parser.add_argument('--new-history', action='store_true',
                        help='start a history where the index release has none')
    parser.add_argument('--backfill', nargs='+', metavar='RUN_DIR',
                        help="write history lines from these runs' verdicts, offline, and stop")
    parser.add_argument('--backfill-out', default='history-backfill.jsonl')
    parser.add_argument('--backfill-held', action='store_true',
                        help='the packs held and never published too')
    options = parser.parse_args(argv)

    if options.backfill:
        lines, unread = backfill(options.backfill, held=options.backfill_held)
        write_history(lines, options.backfill_out)
        print('{} history lines: {}; {} notes not read{}'.format(
            len(lines), options.backfill_out, len(unread),
            ': ' + '; '.join(sorted(set(unread)))[:500] if unread else ''))
        return 0

    md_path = os.path.join(options.out_dir, 'PACKS.md')
    json_path = os.path.join(options.out_dir, 'packs.json')
    history_path = os.path.join(options.out_dir, HISTORY_ASSET)
    seed = []
    for path in options.history_seed:
        with open(path, encoding='utf-8') as f:
            seed.extend(read_history(f.read()))
    # the copy written here last time: where the release lost its own, the
    # last whole one, not to be written over with less
    local = []
    if os.path.exists(history_path):
        with open(history_path, encoding='utf-8') as f:
            local = read_history(f.read())
    releases = fetch_releases(options.repo)
    packs = build(releases, fetch_versions(options.repo))
    try:
        packs, history = with_history(packs, releases, seed, new_history=options.new_history, local=local)
    except NoHistory as error:
        sys.exit(str(error))
    generated = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
    with open(md_path, 'w') as f:
        f.write(markdown(packs, generated))
    with open(json_path, 'w') as f:
        json.dump({'generated': generated, 'packs': packs}, f, indent=1, ensure_ascii=False)
        f.write('\n')
    write_history(history, history_path)
    print('{} packs, {} current: {}, {}; {} in the history'.format(
        len(packs), sum(p['current'] for p in packs), md_path, json_path, len(history)))
    if options.publish:
        publish(options.repo, md_path, json_path, history_path)
        print('published on the {} release'.format(INDEX_TAG))
    return 0


if __name__ == '__main__':
    sys.exit(main())
