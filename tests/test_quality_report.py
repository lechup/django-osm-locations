"""
quality.json: what was measured of a pack and of the one it replaces, schema 1.
"""
import json

from django_osm_locations.quality import report
from django_osm_locations.quality.judge import judge

from .quality_check_dir import ISO, NEW, OLD, api_row, api_rows, write_check_dir

TOP = {'schema', 'pack', 'iso', 'data_as_of', 'built_with', 'commit', 'counts', 'geonames', 'api', 'search',
       'coverage', 'timings', 'compared_with'}
COMPARED = {'pack', 'counts', 'geonames', 'api', 'search', 'verdict', 'hold', 'notes', 'published_on_users_word'}


def quality(tmp_path, **parts):
    here = write_check_dir(tmp_path, **parts)
    return report.build(ISO, OLD, NEW, here, judge(ISO, OLD, NEW, here), built_with='0.4.8',
                        commit='6cc3aa55de4c9eeff9da00cead203403168a2564')


class TestTheSchema:
    def test_its_parts(self, tmp_path):
        found = quality(tmp_path)
        assert set(found) == TOP
        assert set(found['compared_with']) == COMPARED
        assert found['schema'] == report.SCHEMA == 1

    def test_what_built_it(self, tmp_path):
        found = quality(tmp_path)
        assert (found['pack'], found['iso'], found['data_as_of']) == (NEW, ISO, '2026-12-07')
        assert found['built_with'] == '0.4.8'

    def test_it_is_written_as_json(self, tmp_path):
        found = quality(tmp_path)
        report.write(found, str(tmp_path / 'quality.json'))
        assert json.loads((tmp_path / 'quality.json').read_text(encoding='utf-8')) == found


class TestTheNumbers:
    def test_counts_by_index(self, tmp_path):
        found = quality(tmp_path)
        assert found['counts']['places'] == 60686
        assert found['compared_with']['counts']['places'] == 49144
        assert list(found['counts']) == sorted(found['counts'])

    def test_counts_are_the_documents_the_checks_counted(self, tmp_path):
        found = quality(tmp_path, documents_old={'addresses': 13003}, documents_new={'addresses': 13079})
        assert found['counts'] == {'addresses': 13079}
        assert found['compared_with']['counts'] == {'addresses': 13003}

    def test_else_each_pack_s_restore_table(self, tmp_path):
        found = quality(tmp_path, documents_new={'addresses': 13079})
        assert found['counts']['places'] == 60686
        assert found['compared_with']['counts']['places'] == 49144

    def test_geonames(self, tmp_path):
        geo = quality(tmp_path)['geonames']
        assert (geo['towns'], geo['found_pct'], geo['missing'], geo['swallowed']) == (100, 97.0, 3, 1)
        assert geo['found_as'] == {'border': 92, 'point': 5, 'subarea': 0}
        assert geo['missing_largest'][0] == {'name': 'Town 0', 'pop': 9000, 'namesake_km': 12.0}

    def test_the_api_by_area(self, tmp_path):
        new = api_rows() + [api_row('cities', 'english name', 'Las Palmas', ok=False, rank=2)]
        api = quality(tmp_path, api_new=new)['api']
        assert (api['asked'], api['judged'], api['fails']) == (39, 38, 1)
        assert api['fails_by_area'] == {'cities': 1}
        assert api['timed_out'] == 0

    def test_the_api_answers_that_timed_out(self, tmp_path):
        new = api_rows()
        new[1] = dict(new[1], ok=None, timed_out=['/api/addresses/ 2022 ms'])
        api = quality(tmp_path, api_new=new)['api']
        assert (api['judged'], api['fails'], api['timed_out']) == (36, 0, 1)

    def test_search(self, tmp_path):
        search = quality(tmp_path)['search']
        assert (search['asked'], search['first_pct'], search['top20_pct']) == (25, 100.0, 100.0)
        assert search['by_kind'] == {'street': {'asked': 25, 'first_pct': 100.0, 'top20_pct': 100.0}}

    def test_coverage_with_what_was_taken_off(self, tmp_path):
        cov = quality(tmp_path)['coverage']
        assert cov['outside'][0]['name'] == 'Brčko distrikt'
        assert cov['tiers']['municipalities']['coverage'] == 99.97
        assert cov['tiers']['municipalities']['gaps'][0]['km2'] == 14.0

    def test_the_verdict_against_the_old_pack(self, tmp_path):
        compared = quality(tmp_path)['compared_with']
        assert (compared['pack'], compared['verdict'], compared['hold']) == (OLD, 'publish', [])
        assert compared['published_on_users_word'] is None
        assert 'municipalities cover 99.97%' in compared['notes']

    def test_held(self, tmp_path):
        new = api_rows()
        new[3] = dict(new[3], ok=False)
        compared = quality(tmp_path, api_new=new)['compared_with']
        assert (compared['verdict'], compared['hold']) == ('hold', ['API cities fails 0 -> 1'])


class TestWhatWasNotMeasured:
    def test_no_coverage(self, tmp_path):
        assert quality(tmp_path, cov=False)['coverage'] is None

    def test_no_old_api_check(self, tmp_path):
        assert quality(tmp_path, api_old=False)['compared_with']['api'] is None

    def test_no_logs(self, tmp_path):
        assert quality(tmp_path, logs=False)['timings'] is None


class TestTimings:
    def test_each_step_of_the_build(self, tmp_path):
        steps = quality(tmp_path)['timings']['steps']
        assert steps['import'] == 240
        assert steps['recalculate'] == 420
        assert steps['reindex'] == 180
        assert 'done' not in steps

    def test_each_phase_of_the_recalculation(self, tmp_path):
        phases = quality(tmp_path)['timings']['recalculate']
        assert phases == {'areas and lengths': 21.8, 'addresses inherit from their place': 5072.3}

    def test_a_step_run_again_counts_its_last_run(self, tmp_path):
        (tmp_path / 'run.log').write_text(
            '=============== recalculate x 2026-12-07 04:00:00 ===============\n'
            '=============== recalculate x 2026-12-07 05:00:00 ===============\n'
            '=============== opensearch up 2026-12-07 05:10:00 ===============\n')
        assert report.step_timings(str(tmp_path / 'run.log')) == {'recalculate': 600}

    def test_the_date_of_a_pack(self):
        assert report.data_as_of('us-ny-2026-12-07') == '2026-12-07'
        assert report.data_as_of('packs') is None
