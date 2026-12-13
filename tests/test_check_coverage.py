"""
A country is published only when its regions and its municipalities cover it.

Austria's Gemeinden left out Wien and the Statutarstädte, Czechia's obce Praha,
Ukraine's hromady Crimea: every row inside them was in no municipality.
"""
import pytest
from django.contrib.gis.geos import MultiPolygon, Polygon
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings

from django_osm_locations.management.commands.importers import get_importer
from django_osm_locations.management.commands.locations_check_coverage import Command
from django_osm_locations.models import CountrySubarea, Place

pytestmark = pytest.mark.django_db

POLAND = get_importer('poland')


def box(x0, y0, x1, y1):
    return MultiPolygon(Polygon(((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0))))


def division(name, level, border, merged=False, relation=None):
    row = CountrySubarea.objects.create(name=name, border=border, admin_level=level,
                                        relation_osm_id=relation)
    if merged:
        row.mark_as_merged()
    return row


@pytest.fixture
def regions(country):
    """Two voivodeships, the west and the east half of the 10 by 10 country."""
    division('zachodnie', 4, box(0, 0, 5, 10))
    division('wschodnie', 4, box(5, 0, 10, 10))


def gminy(hole=None):
    """Gminy of one degree square over the country, but for the one at ``hole``."""
    for x in range(10):
        for y in range(10):
            if (x, y) != hole:
                division('gmina {}-{}'.format(x, y), 7, box(x, y, x + 1, y + 1))


class TestCoverage:
    def test_a_country_its_tiers_cover(self, regions):
        gminy()
        report = Command.measure(POLAND)
        assert report['tiers']['regions']['coverage'] == pytest.approx(100, abs=0.01)
        assert report['tiers']['municipalities']['coverage'] == pytest.approx(100, abs=0.01)
        assert report['tiers']['municipalities']['gaps'] == []

    def test_a_city_left_out_is_a_gap_and_named(self, regions):
        """Wien: a Land, no Gemeinde."""
        gminy(hole=(5, 5))
        division('Warszawa', 6, box(5, 5, 6, 6))
        report = Command.measure(POLAND)
        tier = report['tiers']['municipalities']
        assert tier['coverage'] == pytest.approx(99, abs=0.1)
        [gap] = tier['gaps']
        assert gap['inside'] == 'Warszawa (countrysubarea 6)'
        assert gap['km2'] == pytest.approx(tier['gaps_km2'], rel=0.01)

    def test_the_regions_are_checked_apart(self, country):
        division('zachodnie', 4, box(0, 0, 5, 10))
        gminy()
        report = Command.measure(POLAND)
        assert report['tiers']['regions']['coverage'] == pytest.approx(50, abs=1)
        assert report['tiers']['municipalities']['coverage'] == pytest.approx(100, abs=0.01)

    def test_a_merged_gmina_still_covers(self, regions):
        """Kraków's gmina is merged into Kraków, and its land is still a gmina's."""
        gminy(hole=(5, 5))
        division('Kraków', 7, box(5, 5, 6, 6), merged=True)
        report = Command.measure(POLAND)
        assert report['tiers']['municipalities']['coverage'] == pytest.approx(100, abs=0.01)

    def test_other_levels_do_not_count(self, regions):
        gminy(hole=(5, 5))
        division('powiat', 6, box(5, 5, 6, 6))
        Place.objects.create(name='Miasto', border=box(5, 5, 6, 6), admin_level=8)
        report = Command.measure(POLAND)
        assert report['tiers']['municipalities']['coverage'] < 99.5

    def test_require_fails_a_short_tier(self, regions):
        gminy(hole=(5, 5))
        with pytest.raises(CommandError, match='municipalities'):
            call_command('locations_check_coverage', 'poland', '--no-water', '--require', '99.5')

    def test_require_passes_a_covered_country(self, regions):
        gminy()
        call_command('locations_check_coverage', 'poland', '--no-water', '--require', '99.5')

    def test_runs_from_the_command_line(self, regions):
        """manage.py runs Django's system checks first, which call_command skips."""
        gminy()
        call_command('locations_check_coverage', 'poland', '--no-water', skip_checks=False)


SVALBARD = 1337397


class TestOutside:
    """Svalbard is Norway's and in no kommune: no gap of the kommuner."""

    def test_a_territory_no_tier_covers_comes_off_the_country(self, regions, monkeypatch):
        gminy(hole=(9, 9))
        division('Svalbard', 4, box(9, 9, 10, 10), relation=SVALBARD)
        whole = Command.measure(POLAND)['country_km2']
        monkeypatch.setattr(POLAND, 'coverage_outside', (SVALBARD,))
        report = Command.measure(POLAND)
        [svalbard] = report['outside']
        assert svalbard['name'] == 'Svalbard'
        assert report['country_km2'] + svalbard['km2'] == pytest.approx(whole, rel=0.001)
        assert report['tiers']['municipalities']['coverage'] == pytest.approx(100, abs=0.01)
        assert report['tiers']['regions']['coverage'] == pytest.approx(100, abs=0.01)

    def test_without_it_the_territory_is_a_gap(self, regions):
        gminy(hole=(9, 9))
        division('Svalbard', 4, box(9, 9, 10, 10), relation=SVALBARD)
        report = Command.measure(POLAND)
        assert report['outside'] == []
        assert report['tiers']['municipalities']['coverage'] == pytest.approx(99, abs=0.1)

    def test_a_territory_not_found_takes_nothing_off(self, regions, monkeypatch):
        gminy(hole=(9, 9))
        monkeypatch.setattr(POLAND, 'coverage_outside', (SVALBARD,))
        report = Command.measure(POLAND)
        assert report['outside'] == [{'relation': SVALBARD, 'name': None, 'km2': None}]
        assert report['tiers']['municipalities']['coverage'] == pytest.approx(99, abs=0.1)
        assert 'relation 1337397 not found' in '\n'.join(Command.summary(report))

    def test_norway_and_ukraine_name_theirs(self):
        assert get_importer('norway').coverage_outside == (1337397, 1337126)
        assert get_importer('ukraine').coverage_outside == (72639,)

    def test_bosnia_names_brcko_district(self):
        assert get_importer('bosnia-herzegovina').coverage_outside == (2528143,)

    def test_georgia_names_tbilisi(self):
        assert get_importer('georgia').coverage_outside == (1996871,)


OSM_LAKE = """<?xml version='1.0' encoding='UTF-8'?>
<osm version="0.6">
  <node id="1" lat="4.9" lon="4.9"/>
  <node id="2" lat="4.9" lon="6.1"/>
  <node id="3" lat="6.1" lon="6.1"/>
  <node id="4" lat="6.1" lon="4.9"/>
  <way id="10">
    <nd ref="1"/><nd ref="2"/><nd ref="3"/><nd ref="4"/><nd ref="1"/>
    <tag k="natural" v="water"/>
  </way>
</osm>
"""


#: A lake drawn as a multipolygon, its way untagged; a building, closed and
#: tagged; and a canal's line, water by its tag and no area.
OSM_LAKE_AND_BUILDINGS = """<?xml version='1.0' encoding='UTF-8'?>
<osm version="0.6">
  <node id="1" lat="4.9" lon="4.9"/>
  <node id="2" lat="4.9" lon="6.1"/>
  <node id="3" lat="6.1" lon="6.1"/>
  <node id="4" lat="6.1" lon="4.9"/>
  <node id="5" lat="7.0" lon="7.0"/>
  <node id="6" lat="7.0" lon="7.1"/>
  <node id="7" lat="7.1" lon="7.1"/>
  <node id="8" lat="8.0" lon="8.0"/>
  <node id="9" lat="8.0" lon="8.1"/>
  <way id="10">
    <nd ref="1"/><nd ref="2"/><nd ref="3"/><nd ref="4"/><nd ref="1"/>
  </way>
  <way id="11">
    <nd ref="5"/><nd ref="6"/><nd ref="7"/><nd ref="5"/>
    <tag k="building" v="yes"/>
  </way>
  <way id="12">
    <nd ref="8"/><nd ref="9"/>
    <tag k="natural" v="water"/>
  </way>
  <relation id="20">
    <member type="way" ref="10" role="outer"/>
    <tag k="type" v="multipolygon"/>
    <tag k="natural" v="water"/>
  </relation>
</osm>
"""


class TestWater:
    """A lake in no gmina is not missing land."""

    def test_the_water_in_a_gap_comes_off_the_country(self, regions, tmp_path):
        gminy(hole=(5, 5))
        extract = tmp_path / 'lake.osm'
        extract.write_text(OSM_LAKE)
        report = Command.measure(POLAND, extract=str(extract))
        tier = report['tiers']['municipalities']
        assert tier['water_km2'] == pytest.approx(tier['gaps_km2'], rel=0.01)
        assert tier['coverage'] == pytest.approx(100, abs=0.01)

    def test_without_an_extract_nothing_comes_off(self, regions):
        gminy(hole=(5, 5))
        tier = Command.measure(POLAND)['tiers']['municipalities']
        assert tier['water_km2'] == 0
        assert tier['coverage'] == pytest.approx(99, abs=0.1)

    def test_water_polygons_are_read_from_the_extract(self, tmp_path):
        extract = tmp_path / 'lake.osm'
        extract.write_text(OSM_LAKE)
        [lake] = list(Command.water_polygons(str(extract)))
        assert lake.bounds == pytest.approx((4.9, 4.9, 6.1, 6.1))

    def test_only_the_water_s_areas(self, tmp_path):
        """
        Not the building's, nor the line tagged as water: a water way comes
        through the pass so that the areas are handed over as they come.
        """
        extract = tmp_path / 'lakes.osm'
        extract.write_text(OSM_LAKE_AND_BUILDINGS)
        [lake] = list(Command.water_polygons(str(extract)))
        assert lake.bounds == pytest.approx((4.9, 4.9, 6.1, 6.1))

    def test_the_nodes_are_looked_up_where_the_import_looks_them_up(self, tmp_path):
        """
        On disk, as the import's are: in memory, Germany's nodes took 13GB
        and the machine with them.
        """
        extract = tmp_path / 'lake.osm'
        extract.write_text(OSM_LAKE)
        cache = tmp_path / 'cache'
        with override_settings(LOCATIONS_LOCATION_STORAGE='sparse_file_array',
                               LOCATIONS_CACHE_DIR=str(cache)):
            polygons = Command.water_polygons(str(extract))
            lake = next(polygons)
            [index] = list(cache.iterdir())
            assert index.name.startswith('osm-node-locations-')
            assert list(polygons) == []
        assert lake.bounds == pytest.approx((4.9, 4.9, 6.1, 6.1))
        assert list(cache.iterdir()) == []


class TestTiers:
    def test_derived_from_the_levels(self):
        assert get_importer('sweden').coverage_tiers() == {
            'regions': (('countrysubarea', (4,)),),
            'municipalities': (('place', (7,)),),
        }

    def test_poland_s_gminy_are_divisions(self):
        assert POLAND.coverage_tiers()['municipalities'] == (('countrysubarea', (7,)),)

    def test_declared_none_is_not_undeclared(self):
        assert get_importer('vatican').coverage_tiers() == {'regions': (), 'municipalities': ()}

    def test_every_importer_names_its_tiers_or_says_it_has_none(self):
        from django_osm_locations.management.commands.importers import registry

        unnamed = sorted(name for name, importer in registry().items()
                         if None in importer.coverage_tiers().values())
        assert unnamed == []

    def test_azerbaijan_s_rayons_baku_s_outer_ones_too(self):
        """Xəzər, Sabunçu and Pirallahı are under no rayon at 6: 829.8 km2 of az-2026-12-08's gap."""
        assert get_importer('azerbaijan').coverage_tiers() == {
            'regions': (('countrysubarea', (4, 6, 7, 8)),),
            'municipalities': (('countrysubarea', (6, 7, 8)),),
        }

    def test_georgia_s_regions_at_3_and_4_its_municipalities_at_6(self):
        """South Ossetia is under no region at 4; the towns at 8 covered 4.39% of ge-2026-12-10."""
        assert get_importer('georgia').coverage_tiers() == {
            'regions': (('countrysubarea', (3, 4)),),
            'municipalities': (('countrysubarea', (6,)),),
        }

    def test_armenia_s_municipalities_are_its_communities(self):
        """The settlements at 6 to 8 covered 6.70% of am-2026-12-10."""
        assert get_importer('armenia').coverage_tiers() == {
            'regions': (('countrysubarea', (4,)),),
            'municipalities': (('countrysubarea', (5,)),),
        }

    def test_belarus_s_regions_take_minsk_and_its_municipalities_the_cities(self):
        """The settlements at 10 covered 4.14% of by-2026-12-11; Minsk and the ten cities are places."""
        assert get_importer('belarus').coverage_tiers() == {
            'regions': (('countrysubarea', (4,)), ('place', (4,))),
            'municipalities': (('countrysubarea', (8,)), ('place', (4, 6))),
        }

    def test_north_macedonia_s_regions_are_the_opstini_and_skopje(self):
        """Level 6 alone, the City of Skopje, covered 2.30% of mk-2026-12-11."""
        assert get_importer('macedonia').coverage_tiers() == {
            'regions': (('countrysubarea', (6, 7)),),
            'municipalities': (('place', (8,)),),
        }

    def test_lithuania_s_municipalities_are_the_savivaldybes(self):
        """The settlements at 8 covered 22.11% of lt-2026-12-11."""
        assert get_importer('lithuania').coverage_tiers() == {
            'regions': (('countrysubarea', (4,)),),
            'municipalities': (('countrysubarea', (5,)),),
        }

    def test_moldova_s_regions_are_at_4(self):
        """Level 3 alone, Transnistria, covered 10.60% of md-2026-12-11."""
        assert get_importer('moldova').coverage_tiers() == {
            'regions': (('countrysubarea', (4,)),),
            'municipalities': (('place', (8,)),),
        }

    def test_the_district_of_columbia_is_its_own_municipality(self):
        """It has no counties: by them, us-dc-2026-12-11 covered 0.00%."""
        assert get_importer('us-district-of-columbia').coverage_tiers() == {
            'regions': (('countrysubarea', (4,)),),
            'municipalities': (('countrysubarea', (4,)),),
        }

    def test_a_state_s_municipalities_are_its_counties(self):
        assert get_importer('us-wyoming').coverage_tiers()['municipalities'] == (('countrysubarea', (6,)),)

    def test_montenegro_s_municipalities_are_the_opstine(self):
        """The settlements at 8 are 1,273 km2 of 13,812 in me-2026-10-19."""
        assert get_importer('montenegro').coverage_tiers() == {
            'regions': (('countrysubarea', (6,)),),
            'municipalities': (('countrysubarea', (6,)),),
        }

    def test_latvia_s_municipalities_are_the_novadi_and_state_cities(self):
        """The towns at 7 covered 0.98% of lv-2026-12-11."""
        assert get_importer('latvia').coverage_tiers() == {
            'regions': (('countrysubarea', (5,)),),
            'municipalities': (('countrysubarea', (5,)),),
        }
