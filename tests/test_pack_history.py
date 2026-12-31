"""
The numbers of every pack ever published: a short quality in packs.json, and
history.jsonl on the `packs` release, kept when a pack's release is deleted.
And the history before quality.json, from the runs' verdicts.
"""
import importlib.util
import json
import os

import pytest

from .quality_check_dir import ISO, NEW, OLD, write_check_dir

HERE = os.path.dirname(os.path.abspath(__file__))
V022 = '0e1d27c1234d4943195b25edc8cb4f89d29899fd'
VERSIONS = {V022: '0.2.2'}


@pytest.fixture(scope='module')
def index():
    path = os.path.join(HERE, '..', 'scripts', 'pack_index.py')
    spec = importlib.util.spec_from_file_location('pack_index_history', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def release(tag, assets=()):
    parts = [{'name': '{}.tar.gz.part00'.format(tag), 'size': 100}]
    return {'tag_name': tag, 'target_commitish': V022, 'draft': False,
            'body': 'Needs django-osm-locations 0.2.0 or later; built with 0.2.2.',
            'name': 'Poland · {}'.format(tag), 'html_url': 'https://x/' + tag,
            'published_at': '2026-12-08T00:00:00Z',
            'assets': parts + [{'name': name, 'size': 9, 'browser_download_url': url} for name, url in assets]}


QUALITY = {'schema': 1, 'pack': 'pl-2026-12-08', 'geonames': {'found_pct': 99.5, 'swallowed': 4},
           'api': {'fails': 5, 'judged': 1147}, 'search': {'first_pct': 100.0, 'top20_pct': 100.0},
           'coverage': {'tiers': {'regions': {'coverage': 100.0}, 'municipalities': {'coverage': 99.99}}},
           'compared_with': {'pack': 'pl-2026-11-29', 'verdict': 'publish', 'published_on_users_word': None}}


class TestQuality:
    def test_the_summary_packs_json_gives(self, index):
        assert index.quality_summary(QUALITY) == {
            'verdict': 'publish', 'published_on_users_word': None, 'geonames_found_pct': 99.5,
            'geonames_swallowed': 4, 'api_fails': 5, 'api_judged': 1147, 'search_first_pct': 100.0,
            'search_top20_pct': 100.0, 'regions_pct': 100.0, 'municipalities_pct': 99.99}

    def test_none_without_one(self, index):
        assert index.quality_summary(None) is None

    def test_read_from_the_release_that_has_one(self, index):
        rel = release('pl-2026-12-08', [('quality.json', 'https://dl/pl-q')])
        packs = index.build([rel, release('pl-2026-11-29')], VERSIONS)
        found = index.gather_quality(packs, [rel], fetch=lambda url: json.dumps(QUALITY))
        assert found == {'pl-2026-12-08': QUALITY}

    def test_one_that_will_not_load_is_left_out(self, index):
        rel = release('pl-2026-12-08', [('quality.json', 'https://dl/pl-q')])
        packs = index.build([rel], VERSIONS)
        assert index.gather_quality(packs, [rel], fetch=lambda url: 'not json') == {}


class TestHistory:
    def line(self, index, pack, quality=None, **more):
        return index.history_line({'pack': pack}, quality, 'quality.json' if quality else 'release', **more)

    def test_every_line_has_the_same_keys(self, index):
        assert tuple(self.line(index, 'pl-2026-11-29')) == index.HISTORY_KEYS

    def test_a_pack_not_there_is_appended(self, index):
        history = [self.line(index, 'pl-2026-11-26')]
        index.merge_history(history, [self.line(index, 'pl-2026-11-29')])
        assert [line['pack'] for line in history] == ['pl-2026-11-26', 'pl-2026-11-29']

    def test_a_pack_replaced_and_deleted_stays(self, index):
        history = [self.line(index, 'pl-2026-11-26'), self.line(index, 'pl-2026-11-29')]
        index.merge_history(history, [self.line(index, 'pl-2026-11-29')])
        assert [line['pack'] for line in history] == ['pl-2026-11-26', 'pl-2026-11-29']

    def test_a_line_is_filled_in_never_overwritten(self, index):
        history = [self.line(index, 'pl-2026-11-29', built_with='0.4.0')]
        index.merge_history(history, [self.line(index, 'pl-2026-11-29', QUALITY, built_with='9.9.9',
                                                url='https://x')])
        [line] = history
        assert (line['quality'], line['source']) == (QUALITY, 'quality.json')
        assert (line['built_with'], line['url']) == ('0.4.0', 'https://x')

    def test_numbers_it_has_are_kept(self, index):
        other = dict(QUALITY, geonames={'found_pct': 1.0})
        history = [self.line(index, 'pl-2026-11-29', QUALITY)]
        index.merge_history(history, [self.line(index, 'pl-2026-11-29', other)])
        assert history[0]['quality'] == QUALITY

    def test_the_index_and_the_history_together(self, index):
        """The history on the index release, a seed merged in, and the packs listed now."""
        rel = release('pl-2026-12-08', [('quality.json', 'https://dl/pl-q')])
        old = release('pl-2026-11-29')
        packs_release = {'tag_name': 'packs', 'assets': [
            {'name': 'history.jsonl', 'browser_download_url': 'https://dl/history'}]}
        history_text = json.dumps(self.line(index, 'pl-2026-11-26')) + '\n'
        seed = [self.line(index, 'pl-2026-11-29', dict(QUALITY, pack='pl-2026-11-29'))]
        fetched = {'https://dl/history': history_text, 'https://dl/pl-q': json.dumps(QUALITY)}
        releases = [rel, old, packs_release]
        packs, history = index.with_history(index.build(releases, VERSIONS), releases, seed,
                                            fetch=fetched.__getitem__)
        assert [line['pack'] for line in history] == ['pl-2026-11-26', 'pl-2026-11-29', 'pl-2026-12-08']
        by = {p['pack']: p for p in packs}
        assert by['pl-2026-12-08']['quality']['api_fails'] == 5
        assert by['pl-2026-11-29']['quality']['geonames_found_pct'] == 99.5   # from the seed
        assert history[1]['built_with'] == '0.2.2'                            # filled from its release

    def test_no_history_yet(self, index):
        """No index release at all: the first publication, which says so."""
        rel = release('pl-2026-12-08')
        packs, history = index.with_history(index.build([rel], VERSIONS), [rel], fetch=pytest.fail,
                                            new_history=True)
        assert [line['pack'] for line in history] == ['pl-2026-12-08']
        assert packs[0]['quality'] is None

    def test_no_index_release_and_no_copy_stops(self, index):
        """Deleted or made again, it looks like the first: today's packs alone were the history."""
        rel = release('pl-2026-12-08')
        with pytest.raises(index.NoHistory, match='there is no packs release'):
            index.with_history(index.build([rel], VERSIONS), [rel], fetch=pytest.fail)

    PACKS_WITHOUT_HISTORY = {'tag_name': 'packs', 'assets': [
        {'name': 'packs.json', 'browser_download_url': 'https://dl/packs.json'}]}

    def test_an_index_release_that_lost_its_history_stops(self, index):
        """
        --clobber deletes the asset before its upload: one that failed left
        the release without it, and a history of today's packs alone would
        go out over every deleted pack's line.
        """
        rel = release('pl-2026-12-08')
        releases = [rel, self.PACKS_WITHOUT_HISTORY]
        with pytest.raises(index.NoHistory, match='--history-seed <a copy>, or --new-history'):
            index.with_history(index.build(releases, VERSIONS), releases, fetch=pytest.fail)

    def test_the_copy_written_here_last_time_is_where_it_starts_then(self, index):
        rel = release('pl-2026-12-08')
        releases = [rel, self.PACKS_WITHOUT_HISTORY]
        local = [self.line(index, 'pl-2026-11-17'), self.line(index, 'pl-2026-11-26')]
        packs, history = index.with_history(index.build(releases, VERSIONS), releases, fetch=pytest.fail,
                                            local=local)
        assert [line['pack'] for line in history] == ['pl-2026-11-17', 'pl-2026-11-26', 'pl-2026-12-08']

    def test_the_index_release_deleted_starts_from_the_copy_too(self, index):
        """Deleted by hand: today's packs alone were written over the only copy left."""
        rel = release('pl-2026-12-08')
        local = [self.line(index, 'pl-2026-11-17')]
        _, history = index.with_history(index.build([rel], VERSIONS), [rel], fetch=pytest.fail, local=local)
        assert [line['pack'] for line in history] == ['pl-2026-11-17', 'pl-2026-12-08']

    def test_or_a_seed_or_asked_to_start_one(self, index):
        rel = release('pl-2026-12-08')
        releases = [rel, self.PACKS_WITHOUT_HISTORY]
        _, seeded = index.with_history(index.build(releases, VERSIONS), releases,
                                       seed=[self.line(index, 'pl-2026-11-17')], fetch=pytest.fail)
        assert [line['pack'] for line in seeded] == ['pl-2026-11-17', 'pl-2026-12-08']
        _, new = index.with_history(index.build(releases, VERSIONS), releases, fetch=pytest.fail,
                                    new_history=True)
        assert [line['pack'] for line in new] == ['pl-2026-12-08']

    def test_the_release_s_own_first_and_what_only_the_copy_here_has(self, index):
        """An upload that failed before --clobber deleted the old asset: the newest line is here alone."""
        rel = release('pl-2026-12-08')
        packs_release = {'tag_name': 'packs', 'assets': [
            {'name': 'history.jsonl', 'browser_download_url': 'https://dl/history'}]}
        releases = [rel, packs_release]
        fetched = {'https://dl/history': json.dumps(self.line(index, 'pl-2026-11-26')) + '\n'}
        _, history = index.with_history(index.build(releases, VERSIONS), releases, fetch=fetched.__getitem__,
                                        local=[self.line(index, 'pl-2026-11-17')])
        assert [line['pack'] for line in history] == ['pl-2026-11-26', 'pl-2026-11-17', 'pl-2026-12-08']

    def test_the_command_stops_before_it_writes_anything(self, index, monkeypatch, tmp_path):
        rel = release('pl-2026-12-08')
        (tmp_path / 'history.jsonl').write_text('')
        monkeypatch.setattr(index, 'fetch_releases', lambda repo: [rel, self.PACKS_WITHOUT_HISTORY])
        monkeypatch.setattr(index, 'fetch_versions', lambda repo: VERSIONS)
        monkeypatch.setattr(index, 'gh', lambda *a: pytest.fail('nothing is published'))
        with pytest.raises(SystemExit, match='has no history.jsonl'):
            index.main(['--out-dir', str(tmp_path), '--publish'])
        assert sorted(p.name for p in tmp_path.iterdir()) == ['history.jsonl']

    def test_the_history_is_uploaded_first_and_alone(self, index, monkeypatch):
        calls = []
        monkeypatch.setattr(index.subprocess, 'run', lambda *a, **k: type('Done', (), {'returncode': 0}))
        monkeypatch.setattr(index, 'gh', lambda *a: calls.append(a))
        index.publish('o/r', 'PACKS.md', 'packs.json', 'history.jsonl')
        uploads = [call for call in calls if call[:2] == ('release', 'upload')]
        assert uploads == [('release', 'upload', 'packs', '-R', 'o/r', '--clobber', 'history.jsonl'),
                           ('release', 'upload', 'packs', '-R', 'o/r', '--clobber', 'PACKS.md', 'packs.json')]

    def test_written_and_read_as_json_lines(self, index, tmp_path):
        history = [self.line(index, 'pl-2026-11-29', QUALITY)]
        index.write_history(history, str(tmp_path / 'history.jsonl'))
        assert index.read_history((tmp_path / 'history.jsonl').read_text()) == history


VERDICTS = [
    {'iso': 'pl', 'old': 'pl-2026-11-17', 'new': 'pl-2026-11-26', 'publish': True, 'hold': [],
     'notes': ['addresses 53765678 -> 53806963', 'countries 1 -> 1',
               'GeoNames found 99.3% -> 99.3%, swallowed 4 -> 4', 'API fails 34 -> 18 of 1129',
               'search first 97.0% -> 100.0%, top 20 100.0% -> 100.0%']},
    {'iso': 'cz', 'old': 'cz-2026-11-24', 'new': 'cz-2026-12-05', 'publish': False,
     'hold': ['search top 20 down 99.5 -> 94.2%'],
     'notes': ['places 100 -> 101', 'regions cover 100.00%', 'municipalities cover 99.98%']},
    {'iso': 'si', 'old': 'si-2026-11-21', 'new': 'si-2026-12-07', 'publish': True, 'hold': [],
     'notes': ['regions: the country has none', 'municipalities cover 100.00%',
               "API fails on questions new to this pack: cities english name 'X'"]},
    {'iso': 'gr', 'old': 'gr-2026-11-22', 'new': 'gr-2026-12-04', 'publish': False,
     'hold': ['API cities fails 7 -> 11'], 'notes': []},
]
PUBLISHED = """\
2026-11-26 12:34:24 pl-2026-11-26 PUBLISH FAILED
2026-11-26 21:03:42 pl-2026-11-26 published (by hand after the missing pack-names.txt)
2026-12-05 13:51:34 cz-2026-12-05 published on the user's word (v0.4.5, judge HOLD on Praha artefacts)
2026-12-07 17:33:01 si-2026-12-07 published; .replaced/si-2026-11-21 removed
"""


class TestBackfill:
    @pytest.fixture
    def run(self, tmp_path):
        (tmp_path / 'verdicts.jsonl').write_text(''.join(json.dumps(v) + '\n' for v in VERDICTS))
        (tmp_path / 'published.txt').write_text(PUBLISHED)
        return str(tmp_path)

    def test_a_line_per_pack_published(self, index, run):
        lines, unread = index.backfill([run])
        assert [line['pack'] for line in lines] == ['pl-2026-11-26', 'cz-2026-12-05', 'si-2026-12-07']
        assert all(tuple(line) == index.HISTORY_KEYS for line in lines)
        assert unread == ["API fails on questions new to this pack: cities english name 'X'"]

    def test_held_ones_too_when_asked(self, index, run):
        lines, _ = index.backfill([run], held=True)
        gr = lines[-1]
        assert gr['pack'] == 'gr-2026-12-04'
        assert gr['published_local'] is None
        assert gr['quality']['compared_with']['published_on_users_word'] is None

    def test_what_the_notes_say(self, index, run):
        pl = index.backfill([run])[0][0]
        quality = pl['quality']
        assert quality['counts'] == {'addresses': 53806963, 'countries': 1}
        assert quality['compared_with']['counts'] == {'addresses': 53765678, 'countries': 1}
        assert (quality['geonames']['found_pct'], quality['geonames']['swallowed']) == (99.3, 4)
        assert (quality['api']['fails'], quality['api']['judged']) == (18, 1129)
        assert quality['compared_with']['api']['fails'] == 34
        assert (quality['search']['first_pct'], quality['compared_with']['search']['first_pct']) == (100.0, 97.0)
        assert (pl['published_local'], pl['source']) == ('2026-11-26 21:03:42', 'verdicts.jsonl')

    def test_the_users_word(self, index, run):
        lines = {line['pack']: line for line in index.backfill([run])[0]}
        assert lines['cz-2026-12-05']['quality']['compared_with']['published_on_users_word'] is True
        assert lines['pl-2026-11-26']['quality']['compared_with']['published_on_users_word'] is False

    def test_coverage(self, index, run):
        lines = {line['pack']: line for line in index.backfill([run])[0]}
        cz = lines['cz-2026-12-05']['quality']['coverage']['tiers']
        assert (cz['regions']['coverage'], cz['municipalities']['coverage']) == (100.0, 99.98)
        si = lines['si-2026-12-07']['quality']['coverage']['tiers']
        assert si['regions']['none'] is True and si['regions']['coverage'] is None
        assert lines['pl-2026-11-26']['quality']['coverage'] is None

    def test_the_same_schema_as_quality_json(self, index, run, tmp_path):
        from django_osm_locations.quality import report
        from django_osm_locations.quality.judge import judge

        here = tmp_path / 'check'
        here.mkdir()
        write_check_dir(here)
        built = report.build(ISO, OLD, NEW, str(here), judge(ISO, OLD, NEW, str(here)))
        backfilled = index.backfill([run])[0][0]['quality']
        assert set(backfilled) == set(built)
        assert set(backfilled['compared_with']) == set(built['compared_with'])
        for part in ('geonames', 'api', 'search'):
            assert set(backfilled[part]) == set(built[part])
        assert set(index.backfill([run])[0][1]['quality']['coverage']) == set(built['coverage'])

    def test_the_command_writes_them_and_does_nothing_else(self, index, run, tmp_path, monkeypatch):
        monkeypatch.setattr(index, 'gh', lambda *a: pytest.fail('no GitHub in a backfill'))
        out = tmp_path / 'backfill.jsonl'
        assert index.main(['--backfill', run, '--backfill-out', str(out)]) == 0
        assert len(out.read_text().splitlines()) == 3
