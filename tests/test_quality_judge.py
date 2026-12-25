"""
The judge: whether a new pack is published without asking, against the pack
it replaces. The rules as they stood with 0.4.8, when judge.py moved here.
"""
import pytest

from django_osm_locations.quality.judge import (
    COVERAGE_REQUIRED, FIXED_AREAS, counts, judge, verdict_line,
)

from .quality_check_dir import COUNTS, ISO, NEW, OLD, api_row, api_rows, coverage, geonames_result, \
    search_row, search_rows, write_check_dir


def verdict(tmp_path, **parts):
    return judge(ISO, OLD, NEW, write_check_dir(tmp_path, **parts))


class TestAPackThatHoldsUp:
    def test_it_is_published(self, tmp_path):
        found = verdict(tmp_path)
        assert found['publish'] is True
        assert found['hold'] == []

    def test_and_what_was_seen_is_noted(self, tmp_path):
        notes = verdict(tmp_path)['notes']
        assert 'places 49144 -> 60686' in notes
        assert 'GeoNames found 95.0% -> 97.0%, swallowed 2 -> 1' in notes
        assert 'API fails 0 -> 0 of 37' in notes
        assert 'search first 100.0% -> 100.0%, top 20 100.0% -> 100.0%' in notes
        assert 'municipalities cover 99.97%' in notes

    def test_the_line_the_queue_logs(self, tmp_path):
        found = verdict(tmp_path)
        assert verdict_line(found).startswith('PUBLISH ba-2026-12-07: addresses 1119217 -> 1119217;')


class TestTheRestore:
    def test_an_index_that_lost_more_than_three_percent(self, tmp_path):
        found = verdict(tmp_path, counts_new=dict(COUNTS, streets=67000))
        assert 'streets down 3.2% (69194 -> 67000)' in found['hold']

    def test_three_percent_is_allowed(self, tmp_path):
        assert verdict(tmp_path, counts_new=dict(COUNTS, streets=67200))['publish']

    def test_an_index_gone(self, tmp_path):
        new = {k: v for k, v in COUNTS.items() if k != 'addresses'}
        assert 'addresses missing from the new pack' in verdict(tmp_path, counts_new=new)['hold']

    def test_nothing_restored(self, tmp_path):
        assert 'the new pack did not restore' in verdict(tmp_path, counts_new={})['hold']

    def test_no_table_is_an_error_as_it_was(self, tmp_path):
        """judge.py failed, and the queue held the pack; so it still does."""
        with pytest.raises(FileNotFoundError):
            verdict(tmp_path, counts_old=False)

    def test_counts_by_index(self, tmp_path):
        write_check_dir(tmp_path)
        assert counts(str(tmp_path / 'load-old.txt'), ISO) == COUNTS


#: mk-2026-12-11 against mk-2026-10-19: the restores' tables, which count each
#: nested ancestry entry, and the documents themselves
MK_TABLE_OLD = dict(COUNTS, addresses=78368, streets=21199)
MK_TABLE_NEW = dict(COUNTS, addresses=71455, streets=20155)
MK_OLD = dict(COUNTS, addresses=13003, streets=4659)
MK_NEW = dict(COUNTS, addresses=13079, streets=4683)


class TestTheDocumentsCounted:
    """The checks count each index's documents while the pack is loaded; the restores' tables do not."""

    def test_a_shorter_path_is_no_document_lost(self, tmp_path):
        found = verdict(tmp_path, counts_old=MK_TABLE_OLD, counts_new=MK_TABLE_NEW,
                        documents_old=MK_OLD, documents_new=MK_NEW)
        assert found['publish'], found['hold']
        assert 'addresses 13003 -> 13079' in found['notes']

    def test_as_the_tables_alone_held_it(self, tmp_path):
        found = verdict(tmp_path, counts_old=MK_TABLE_OLD, counts_new=MK_TABLE_NEW)
        assert 'addresses down 8.8% (78368 -> 71455)' in found['hold']

    def test_documents_lost_hold_where_the_tables_agree(self, tmp_path):
        found = verdict(tmp_path, documents_old=MK_OLD, documents_new=dict(MK_NEW, addresses=12000))
        assert 'addresses down 7.7% (13003 -> 12000)' in found['hold']

    def test_one_pack_not_counted_and_both_come_from_the_tables(self, tmp_path):
        found = verdict(tmp_path, counts_old=MK_TABLE_OLD, counts_new=MK_TABLE_NEW, documents_new=MK_NEW)
        assert 'addresses 78368 -> 71455' in found['notes']

    def test_nothing_counted_in_the_new_pack(self, tmp_path):
        assert 'the new pack did not restore' in verdict(tmp_path, documents_old=MK_OLD, documents_new={})['hold']

    def test_both_counted_and_the_tables_not_needed(self, tmp_path):
        found = verdict(tmp_path, counts_old=False, counts_new=False, documents_old=MK_OLD, documents_new=MK_NEW)
        assert found['publish'], found['hold']


class TestGeoNames:
    def test_half_a_point_down_is_allowed(self, tmp_path):
        geo = {OLD: geonames_result(missing=3), NEW: geonames_result(missing=3)}
        assert verdict(tmp_path, geonames=geo)['publish']

    def test_more_down_holds(self, tmp_path):
        geo = {OLD: geonames_result(missing=3), NEW: geonames_result(missing=4)}
        assert 'GeoNames found down 97.0 -> 96.0%' in verdict(tmp_path, geonames=geo)['hold']

    def test_a_town_swallowed_more_holds(self, tmp_path):
        geo = {OLD: geonames_result(swallowed=1), NEW: geonames_result(swallowed=2)}
        assert 'GeoNames swallowed up 1 -> 2' in verdict(tmp_path, geonames=geo)['hold']

    def test_one_swallowed_is_allowed(self, tmp_path):
        geo = {OLD: geonames_result(swallowed=0), NEW: geonames_result(swallowed=1)}
        assert verdict(tmp_path, geonames=geo)['publish']

    def test_none_for_the_new_pack(self, tmp_path):
        found = verdict(tmp_path, geonames={OLD: geonames_result()})
        assert 'no GeoNames result for the new pack' in found['hold']


class TestTheAPI:
    def test_a_new_failure_where_the_questions_are_fixed(self, tmp_path):
        new = api_rows()
        new[3] = dict(new[3], ok=False)  # cities: Sarajevo
        assert 'API cities fails 0 -> 1' in verdict(tmp_path, api_new=new)['hold']

    def test_an_answer_that_timed_out_is_not_judged_and_is_noted(self, tmp_path):
        """de-2026-12-25: 20 million addresses counted to 16 in the 2 s the API allows."""
        new = api_rows()
        new[1] = dict(new[1], ok=None, detail='api 15949354 index 20222533',
                      timed_out=['/api/addresses/ 2022 ms'])
        found = verdict(tmp_path, api_new=new)
        assert found['publish']
        assert "API timed out, not judged, 0 -> 1: listing total 'places'" in found['notes']

    def test_every_fixed_area_counts(self):
        assert FIXED_AREAS == {'country', 'cities', 'errors', 'filters', 'known', 'listing', 'order', 'paging'}

    def test_a_question_only_the_new_pack_was_asked_is_noted(self, tmp_path):
        """es-2026-12-06: "Las Palmas", an English name the old pack did not have."""
        new = api_rows() + [api_row('cities', 'english name', 'Las Palmas', ok=False, rank=2)]
        found = verdict(tmp_path, api_new=new)
        assert found['publish']
        assert "API fails on questions new to this pack: cities english name 'Las Palmas'" in found['notes']

    def test_a_question_only_the_old_pack_was_asked_does_not_count_either(self, tmp_path):
        old = api_rows() + [api_row('cities', 'english name', 'Sarajevo', ok=False)]
        new = api_rows()
        new[3] = dict(new[3], ok=False)
        assert 'API cities fails 0 -> 1' in verdict(tmp_path, api_old=old, api_new=new)['hold']

    def test_elsewhere_two_more_or_one_percent_are_allowed(self, tmp_path):
        new = api_rows()
        for i in (8, 9):  # streets
            new[i] = dict(new[i], ok=False)
        assert verdict(tmp_path, api_new=new)['publish']

    def test_and_more_holds(self, tmp_path):
        new = api_rows()
        for i in (8, 9, 10):
            new[i] = dict(new[i], ok=False)
        assert 'API fails up 0 -> 3' in verdict(tmp_path, api_new=new)['hold']

    def test_no_check_of_the_new_pack(self, tmp_path):
        assert 'no API check of the new pack' in verdict(tmp_path, api_new=[])['hold']

    def test_the_reasons_come_in_one_order(self, tmp_path):
        """A set's order changed from run to run; the reasons do not."""
        new = api_rows()
        new[0] = dict(new[0], ok=False)   # country
        new[1] = dict(new[1], ok=False)   # listing
        new[3] = dict(new[3], ok=False)   # cities
        hold = verdict(tmp_path, api_new=new)['hold']
        assert hold[:3] == ['API cities fails 0 -> 1', 'API country fails 0 -> 1', 'API listing fails 0 -> 1']


class TestSearch:
    def test_first_down_more_than_three_points(self, tmp_path):
        new = search_rows()
        new[0] = dict(new[0], rank=2)
        found = verdict(tmp_path, search_new=new)
        assert 'search first down 100.0 -> 96.0%' in found['hold']
        assert not any(h.startswith('search top 20') for h in found['hold'])

    def test_out_of_the_first_twenty(self, tmp_path):
        new = search_rows()
        new[0] = dict(new[0], rank=None)
        assert 'search top 20 down 100.0 -> 96.0%' in verdict(tmp_path, search_new=new)['hold']

    def test_too_few_to_compare(self, tmp_path):
        new = [search_row('Ferhadija Sarajevo', rank=None)] + search_rows(18)
        assert verdict(tmp_path, search_old=search_rows(19), search_new=new)['publish']

    def test_no_check_of_the_new_pack(self, tmp_path):
        assert 'no search check of the new pack' in verdict(tmp_path, search_new=False)['hold']


class TestCoverage:
    def test_below_what_is_required(self, tmp_path):
        """ba-2026-12-07, with Brčko District in no municipality."""
        cov = coverage(municipalities=99.02, gaps=[
            {'km2': 493.3, 'water_km2': 4.6, 'inside': 'Omerbegovača (place 9)'},
            {'km2': 14.0, 'water_km2': 0.0, 'inside': 'Federacija Bosne i Hercegovine (countrysubarea 4)'}])
        found = verdict(tmp_path, cov=cov)
        assert ('municipalities cover 99.02% (Omerbegovača 489 km2, Federacija Bosne i Hercegovine 14 km2)'
                in found['hold'])

    def test_what_is_required(self):
        assert COVERAGE_REQUIRED == 99.5

    def test_not_measured(self, tmp_path):
        assert 'coverage not measured' in verdict(tmp_path, cov=False)['hold']

    def test_a_country_without_regions(self, tmp_path):
        cov = coverage()
        cov['tiers']['regions'] = {'levels': [], 'none': True, 'coverage': None, 'gaps': []}
        found = verdict(tmp_path, cov=cov)
        assert found['publish']
        assert 'regions: the country has none' in found['notes']

    def test_a_tier_not_named(self, tmp_path):
        cov = coverage()
        cov['tiers']['regions'] = {'levels': None, 'none': False, 'coverage': None, 'gaps': []}
        assert 'no regions named' in verdict(tmp_path, cov=cov)['hold']
