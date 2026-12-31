"""
The shell steps between a build and its pack, run as bash runs them.

``pack-snapshot.sh`` tars what the cluster wrote, and ``country-db.sh`` then
deletes the indexes and drops the database: a snapshot that cannot be
restored must stop the first, and a country with nothing from before must
not stop the second, hours in, without a word.
"""
import json
import pathlib
import subprocess

import pytest

SCRIPTS = pathlib.Path(__file__).resolve().parent.parent / 'scripts'


def pack(tmp_path, state):
    """Run pack-snapshot.sh on a repository whose manifest says ``state`` of pl-2026-12-31."""
    source = tmp_path / 'pl'
    source.mkdir()
    snapshot = {'name': 'pl-2026-12-31', 'uuid': 'x', 'state': state, 'version': '2.18.0'}
    (source / 'index-0').write_text(json.dumps({'snapshots': [snapshot]}))
    # a PYTHON that fails: what comes after the manifest is not run here
    return subprocess.run(
        ['bash', str(SCRIPTS / 'pack-snapshot.sh'), 'pl-2026-12-31', str(source), str(tmp_path / 'out')],
        cwd=tmp_path, env={'PATH': '/usr/bin:/bin', 'PYTHON': 'false'},
        capture_output=True, text=True, timeout=60)


class TestPackSnapshot:
    @pytest.mark.parametrize('state', [0, 2, 3])
    def test_a_snapshot_that_is_not_whole_is_not_packed(self, tmp_path, state):
        """0 in progress, 2 failed, 3 partial: OpenSearch restores none of them whole."""
        done = pack(tmp_path, state)
        assert done.returncode != 0
        assert 'pl-2026-12-31 is not a whole snapshot (its state in index-0 is {}'.format(state) in done.stderr
        assert not (tmp_path / 'out').exists()

    def test_a_whole_one_goes_on(self, tmp_path):
        done = pack(tmp_path, 1)
        assert 'not a whole snapshot' not in done.stderr
        # as far as the registers, which the failing PYTHON stops
        assert 'could not tell which registers pl' in done.stderr


def former_slugs(tmp_path, dumps=(), **env):
    """``former``, as country-db.sh's lines before the reindex leave it, run under its set -euo pipefail."""
    text = (SCRIPTS / 'country-db.sh').read_text()
    start = text.index('SLUGS=dist/slugs\n')
    end = text.index('\n', text.index('for file in $FORMER_SLUGS'))
    (tmp_path / 'dist' / 'slugs').mkdir(parents=True)
    for dump in dumps:
        (tmp_path / 'dist' / 'slugs' / dump).write_bytes(b'')
    script = 'set -euo pipefail\nISO=pl\n' + text[start:end] + '\nprintf "%s\\n" "${former[@]+"${former[@]}"}"\necho done\n'
    done = subprocess.run(['bash', '-c', script], cwd=tmp_path, env={'PATH': '/usr/bin:/bin', **env},
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    lines = done.stdout.splitlines()
    assert lines[-1] == 'done'
    return [line for line in lines[:-1] if line]


class TestCountryDbFormerSlugs:
    def test_a_first_build_has_none_and_goes_on(self, tmp_path):
        """ls of no match failed, and set -e ended the script before the reindex."""
        assert former_slugs(tmp_path) == []

    def test_the_newest_dump_of_the_country(self, tmp_path):
        found = former_slugs(tmp_path, ['pl-2026-11-17.jsonl.gz', 'pl-2026-12-17.jsonl.gz',
                                        'pt-2026-12-20.jsonl.gz'])
        assert found == ['--former-slugs', 'dist/slugs/pl-2026-12-17.jsonl.gz']

    def test_one_named_by_the_caller(self, tmp_path):
        found = former_slugs(tmp_path, ['pl-2026-12-17.jsonl.gz'], FORMER_SLUGS='a.jsonl.gz b.jsonl.gz')
        assert found == ['--former-slugs', 'a.jsonl.gz', '--former-slugs', 'b.jsonl.gz']

    def test_none_when_the_caller_says_none(self, tmp_path):
        assert former_slugs(tmp_path, ['pl-2026-12-17.jsonl.gz'], FORMER_SLUGS='') == []
