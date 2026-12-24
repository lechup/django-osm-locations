#!/usr/bin/env python3
"""
A pack's quality.json on its release: as an asset, and as a table in the notes.

``locations_compare_packs`` writes quality.json beside the checks: what was
measured of the new pack and of the one it replaces, and the verdict. A
publish script puts it on the pack's release, so the numbers stay with the
pack and the pack index can gather them (``pack_index.py``):

    scripts/pack_quality.py notes quality.json >> notes.md   # the table, new against old
    scripts/pack_quality.py users-word quality.json          # published though the judge held it
    scripts/pack_quality.py upload pl-2026-12-07 quality.json

``upload`` needs the GitHub CLI, ``gh``, signed in. Standard library only, so
it runs as ``python3 -I`` beside pack_index.py.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile

REPO = 'lechup/django-osm-locations'
ASSET = 'quality.json'


def load(path):
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def save(quality, path):
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(quality, f, ensure_ascii=False, indent=1)
        f.write('\n')


def _get(part, *keys):
    for key in keys:
        if not isinstance(part, dict):
            return None
        part = part.get(key)
    return part


def _number(value):
    return '' if value is None else '{:,}'.format(value)


def _pct(value):
    return '' if value is None else '{:.1f}%'.format(value)


def _fails(api):
    if not api or api.get('fails') is None:
        return ''
    return '{} of {}'.format(api['fails'], api['judged']) if api.get('judged') else str(api['fails'])


def rows(quality):
    """(what, old, new) for each line of the table."""
    old = quality.get('compared_with') or {}
    out = []
    counts_old, counts_new = old.get('counts') or {}, quality.get('counts') or {}
    for index in sorted(set(counts_old) | set(counts_new)):
        out.append((index, _number(counts_old.get(index)), _number(counts_new.get(index))))
    out += [
        ('GeoNames towns found', _pct(_get(old, 'geonames', 'found_pct')),
         _pct(_get(quality, 'geonames', 'found_pct'))),
        ('towns swallowed by a namesake', _number(_get(old, 'geonames', 'swallowed')),
         _number(_get(quality, 'geonames', 'swallowed'))),
        ('API checks failed', _fails(old.get('api')), _fails(quality.get('api'))),
        ('searches found first', _pct(_get(old, 'search', 'first_pct')),
         _pct(_get(quality, 'search', 'first_pct'))),
        ('searches in the first 20', _pct(_get(old, 'search', 'top20_pct')),
         _pct(_get(quality, 'search', 'top20_pct'))),
    ]
    for name, tier in (_get(quality, 'coverage', 'tiers') or {}).items():
        shown = 'none in the country' if tier.get('none') else (
            '' if tier.get('coverage') is None else '{:.2f}%'.format(tier['coverage']))
        out.append(('{} cover'.format(name), '', shown))
    return out


def notes(quality):
    """The release notes' table: the new pack against the one it replaced, and the verdict."""
    old = quality.get('compared_with') or {}
    lines = ['### Checks', '']
    if old.get('pack'):
        lines += ['Against {}, the pack it replaces, restored and asked the same questions.'.format(old['pack']),
                  '']
    lines += ['| | {} | {} |'.format(old.get('pack') or 'before', quality['pack']), '|---|---:|---:|']
    lines += ['| {} | {} | {} |'.format(*row) for row in rows(quality)]
    if old.get('verdict'):
        lines.append('')
        if old['verdict'] == 'publish':
            lines.append('Passed the checks.')
        else:
            lines.append('Held by the checks: {}.'.format('; '.join(old.get('hold') or [])))
            if old.get('published_on_users_word'):
                lines.append('Published on the maintainer\'s word.')
    lines += ['', 'The numbers are in `{}` beside the pack.'.format(ASSET)]
    return '\n'.join(lines) + '\n'


def users_word(quality):
    """Mark it published though the judge held it."""
    quality.setdefault('compared_with', {})['published_on_users_word'] = True
    return quality


def upload(pack, path, repo=REPO):
    """Put the file on the pack's release as quality.json, replacing one there."""
    with tempfile.TemporaryDirectory() as tmp:
        named = os.path.join(tmp, ASSET)
        shutil.copyfile(path, named)
        subprocess.run(['gh', 'release', 'upload', pack, '-R', repo, '--clobber', named], check=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('notes', help='print the table for the release notes').add_argument('quality')
    sub.add_parser('users-word', help='mark it published on the maintainer\'s word, '
                   'though the checks held it').add_argument('quality')
    up = sub.add_parser('upload', help='put it on the pack\'s release')
    up.add_argument('pack')
    up.add_argument('quality')
    up.add_argument('--repo', default=REPO)
    options = parser.parse_args(argv)
    if options.command == 'notes':
        sys.stdout.write(notes(load(options.quality)))
    elif options.command == 'users-word':
        save(users_word(load(options.quality)), options.quality)
    else:
        upload(options.pack, options.quality, options.repo)
    return 0


if __name__ == '__main__':
    sys.exit(main())
