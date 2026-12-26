"""
Per-country admin_level conventions, and keeping the neighbours out.

The levels below were read from each country's own Geofabrik extract, not from
the wiki -- Isle of Man taught that lesson. An extract is a rectangle, so every
one of these also contains slices of its neighbours.
"""
import pytest

from django_osm_locations.management.commands.importers.austria import AustriaImporter
from django_osm_locations.management.commands.importers.belgium import BelgiumImporter
from django_osm_locations.management.commands.importers.czechia import CzechiaImporter
from django_osm_locations.management.commands.importers.denmark import DenmarkImporter
from django_osm_locations.management.commands.importers.france import FranceImporter
from django_osm_locations.management.commands.importers.finland import FinlandImporter
from django_osm_locations.management.commands.importers.ireland import IrelandImporter
from django_osm_locations.management.commands.importers.italy import ItalyImporter
from django_osm_locations.management.commands.importers.netherlands import NetherlandsImporter
from django_osm_locations.management.commands.importers.norway import NorwayImporter
from django_osm_locations.management.commands.importers.portugal import PortugalImporter
from django_osm_locations.management.commands.importers.romania import RomaniaImporter
from django_osm_locations.management.commands.importers.spain import SpainImporter
from django_osm_locations.management.commands.importers.sweden import SwedenImporter
from django_osm_locations.management.commands.importers.switzerland import SwitzerlandImporter
from django_osm_locations.management.commands.importers.united_kingdom import UnitedKingdomImporter
from django_osm_locations.management.commands.importers.bulgaria import BulgariaImporter
from django_osm_locations.management.commands.importers.greece import GreeceImporter
from django_osm_locations.management.commands.importers.hungary import HungaryImporter
from django_osm_locations.management.commands.importers.serbia import SerbiaImporter
from django_osm_locations.management.commands.importers.slovakia import SlovakiaImporter
from django_osm_locations.management.commands.importers.slovenia import SloveniaImporter
from django_osm_locations.management.commands.importers.croatia import CroatiaImporter
from django_osm_locations.management.commands.importers.luxembourg import LuxembourgImporter
from django_osm_locations.management.commands.importers.lithuania import LithuaniaImporter
from django_osm_locations.management.commands.importers.latvia import LatviaImporter
from django_osm_locations.management.commands.importers.estonia import EstoniaImporter
from django_osm_locations.management.commands.importers.cyprus import CyprusImporter
from django_osm_locations.management.commands.importers.iceland import IcelandImporter
from django_osm_locations.management.commands.importers.albania import AlbaniaImporter
from django_osm_locations.management.commands.importers.malta import MaltaImporter
from django_osm_locations.management.commands.importers.north_macedonia import NorthMacedoniaImporter
from django_osm_locations.management.commands.importers.montenegro import MontenegroImporter
from django_osm_locations.management.commands.importers.belarus import BelarusImporter
from django_osm_locations.management.commands.importers.bosnia_herzegovina import BosniaHerzegovinaImporter
from django_osm_locations.management.commands.importers.moldova import MoldovaImporter
from django_osm_locations.management.commands.importers.kosovo import KosovoImporter
from django_osm_locations.management.commands.importers.ukraine import UkraineImporter
from django_osm_locations.management.commands.importers.andorra import AndorraImporter
from django_osm_locations.management.commands.importers.monaco import MonacoImporter
from django_osm_locations.management.commands.importers.liechtenstein import LiechtensteinImporter
from django_osm_locations.management.commands.importers.georgia import GeorgiaImporter
from django_osm_locations.management.commands.importers.armenia import ArmeniaImporter
from django_osm_locations.management.commands.importers.azerbaijan import AzerbaijanImporter
from django_osm_locations.management.commands.importers.san_marino import SanMarinoImporter
from django_osm_locations.management.commands.importers.vatican import VaticanImporter
from django_osm_locations.management.commands.importers.turkey import TurkeyImporter
from django_osm_locations.management.commands.importers.nordic import AdminLevelImporter

ADMIN = {'boundary': 'administrative', 'name': 'Somewhere'}


def admin(level, **extra):
    return {**ADMIN, 'admin_level': level, **extra}


class TestLevelsPerCountry:
    @pytest.mark.parametrize('importer,subareas,places,subplaces', [
        # Denmark: 5 regions, 98 kommuner, no admin level for towns
        (DenmarkImporter, ('4',), ('7',), ('9', '10')),
        # Norway: fylker, 389 kommuner, bydeler in Oslo and Bergen
        (NorwayImporter, ('4',), ('7',), ('9',)),
        # Finland: maakunnat and seutukunnat, municipalities one level deeper
        (FinlandImporter, ('4', '7'), ('8',), ('9', '10', '11')),
        # Netherlands: 12 provinces, 432 gemeenten, wijken and buurten
        (NetherlandsImporter, ('4',), ('8',), ('9', '10')),
        # UK: nations, metropolitan counties, counties and Northern
        # Ireland's districts are all divisions; districts elsewhere are 8
        (UnitedKingdomImporter, ('4', '5', '6', '7'), ('8',), ('9', '10')),
        # France: regions and departements, then 35,099 communes
        (FranceImporter, ('4', '6'), ('8',), ('9', '10', '11')),
        # Sweden: län, 290 kommuner, stadsdelar; the sparse distrikt at 8 left out
        (SwedenImporter, ('4',), ('7',), ('9', '10')),
        # Switzerland: cantons, Bern's regions, districts, then Gemeinden
        (SwitzerlandImporter, ('4', '5', '6'), ('8',), ('9', '10')),
        # Austria: Länder and Bezirke, Gemeinden, city districts; no Katastralgemeinden
        (AustriaImporter, ('4', '6'), ('8',), ('9',)),
        # Belgium: regions, provinces, arrondissements; gemeenten; deelgemeenten
        (BelgiumImporter, ('4', '6', '7'), ('8',), ('9',)),
        # Czechia: kraje and okresy, obce, city districts and části obce
        (CzechiaImporter, ('4', '5'), ('8',), ('9', '10')),
        # Portugal: autonomous regions and distritos, concelhos, freguesias
        (PortugalImporter, ('4', '6'), ('7',), ('8',)),
        # Romania: județe, municipalities and communes, Bucharest's sectors
        (RomaniaImporter, ('4',), ('8',), ('9', '10')),
        # Ireland: provinces to municipal districts; towns are nodes; townlands
        (IrelandImporter, ('5', '6', '7', '8'), (), ('10',)),
        # Italy: regioni and province, comuni, then zone, municipi, quartieri
        (ItalyImporter, ('4', '6'), ('8',), ('9', '10', '11')),
        # Spain: comunidades and provincias, municipios, then below them
        (SpainImporter, ('4', '6'), ('8',), ('9', '10', '11')),
        # Greece: Athos, administrations, regions, units; dimoi; their parts
        (GreeceImporter, ('3', '4', '5', '6'), ('7',), ('8', '9', '10')),
        # Hungary: megyék and járások, municipalities, kerületek and below
        (HungaryImporter, ('6', '7'), ('8',), ('9', '10', '11')),
        # Slovakia: kraje and okresy; obce, and Bratislava and Košice at 5
        (SlovakiaImporter, ('4', '6'), ('5', '8'), ('9', '10', '11')),
        # Bulgaria: oblasti, obshtini, Sofia's raioni; settlements; quarters
        (BulgariaImporter, ('4', '5', '6'), ('8',), ('9', '10')),
        # Serbia: everything down to opštine is a division; naselja are places
        (SerbiaImporter, ('4', '6', '7', '8'), ('9',), ('10',)),
        # Slovenia: no region covers the country; občine; naselja
        (SloveniaImporter, (), ('8',), ('9', '10')),
        (CroatiaImporter, ('4', '7'), ('8',), ('9', '10')),
        (LuxembourgImporter, ('6',), ('8',), ('9', '10')),
        (LithuaniaImporter, ('4', '5', '6'), ('8',), ('10',)),
        # Latvia: pagasti are territory, so a division; towns at 7
        (LatviaImporter, ('5', '8'), ('7',), ('9', '10')),
        (EstoniaImporter, ('6', '7'), ('8', '9'), ('10',)),
        # Cyprus: the whole island; northern municipalities and villages
        (CyprusImporter, ('3', '5', '6'), ('7', '8'), ('9',)),
        (IcelandImporter, ('5',), ('6',), ('8', '9', '10')),
        (AlbaniaImporter, ('6', '7'), ('8',), ('9', '10')),
        (MaltaImporter, ('7',), ('8',), ('10',)),
        (NorthMacedoniaImporter, ('6', '7'), ('8',), ('9',)),
        (MontenegroImporter, ('6',), ('8',), ('9',)),
        # Belarus: sel'savety at 8 are territory; settlements at 10
        (BelarusImporter, ('4', '6', '8'), ('10',), ('9',)),
        (BosniaHerzegovinaImporter, ('4', '5', '6', '7'), ('9',), ('8', '10', '11')),
        # Moldova: Transnistria and Gagauzia kept as divisions
        (MoldovaImporter, ('3', '4', '5'), ('8',), ('7', '9')),
        (KosovoImporter, ('5', '6'), ('8',), ('9', '10')),
        (AndorraImporter, (), ('7',), ()),
        (MonacoImporter, (), ('8',), ('10',)),
        (LiechtensteinImporter, ('6',), ('8',), ()),
        # Georgia: Abkhazia and South Ossetia kept as divisions
        (GeorgiaImporter, ('3', '4', '6'), ('8',), ('10',)),
        # Armenia: settlements at three levels, all of them places
        (ArmeniaImporter, ('4', '5'), ('6', '7', '8'), ('10',)),
        # Azerbaijan: no settlement has a boundary
        (AzerbaijanImporter, ('4', '6', '7', '8'), (), ()),
        (SanMarinoImporter, (), ('8',), ('9',)),
        (VaticanImporter, (), (), ()),
        # Turkey: iller; an ilçe is the place; mahalleler and köyler below
        (TurkeyImporter, ('4',), ('6',), ('7', '8', '9', '10')),
    ])
    def test_levels(self, importer, subareas, places, subplaces):
        assert importer.countrysubarea_levels == subareas
        assert importer.place_levels == places
        assert importer.placesubarea_levels == subplaces

    @pytest.mark.parametrize('importer', [
        DenmarkImporter, NorwayImporter, FinlandImporter, NetherlandsImporter,
        UnitedKingdomImporter, FranceImporter, SwedenImporter, SwitzerlandImporter,
        AustriaImporter, BelgiumImporter, CzechiaImporter, PortugalImporter, RomaniaImporter,
        IrelandImporter, ItalyImporter, SpainImporter, GreeceImporter, HungaryImporter,
        SlovakiaImporter, BulgariaImporter, SerbiaImporter, SloveniaImporter,
        CroatiaImporter, LuxembourgImporter, LithuaniaImporter, LatviaImporter,
        EstoniaImporter, CyprusImporter, IcelandImporter, AlbaniaImporter, MaltaImporter,
        NorthMacedoniaImporter, MontenegroImporter, BelarusImporter,
        BosniaHerzegovinaImporter, MoldovaImporter, KosovoImporter, AndorraImporter,
        MonacoImporter, LiechtensteinImporter, GeorgiaImporter, ArmeniaImporter,
        AzerbaijanImporter, SanMarinoImporter, VaticanImporter, TurkeyImporter,
    ])
    def test_a_level_is_never_two_things_at_once(self, importer):
        levels = (importer.countrysubarea_levels + importer.place_levels
                  + importer.placesubarea_levels)
        assert len(levels) == len(set(levels)), importer.__name__


class TestPredicates:
    def test_denmark_kommune_is_a_place_not_a_subarea(self):
        kommune = admin('7')
        assert DenmarkImporter._is_relation_place(1, kommune, []) is True
        assert DenmarkImporter._is_relation_countrysubarea(1, kommune, []) is False

    def test_finland_municipality_is_one_level_deeper_than_denmark(self):
        assert FinlandImporter._is_relation_place(1, admin('8'), []) is True
        assert FinlandImporter._is_relation_place(1, admin('7'), []) is False
        assert DenmarkImporter._is_relation_place(1, admin('8'), []) is False

    def test_finland_treats_seutukunta_as_a_division(self):
        assert FinlandImporter._is_relation_countrysubarea(1, admin('7'), []) is True

    def test_a_boundary_must_be_administrative(self):
        for tags in ({'admin_level': '4', 'name': 'X'},
                     {'admin_level': '4', 'name': 'X', 'boundary': 'political'}):
            assert DenmarkImporter._is_relation_countrysubarea(1, tags, []) is False

    def test_a_boundary_must_be_named(self):
        assert DenmarkImporter._is_relation_countrysubarea(
            1, {'admin_level': '4', 'boundary': 'administrative'}, []) is False

    @pytest.mark.parametrize('place_type,expected', [
        ('city', True), ('town', True), ('village', True), ('hamlet', True),
        # Norway tags 105,989 farms and 30,469 isolated dwellings as places
        ('farm', False), ('isolated_dwelling', False), ('locality', False),
        ('islet', False),
    ])
    def test_only_real_settlements_become_places(self, place_type, expected):
        tags = {'place': place_type, 'name': 'X'}
        assert NorwayImporter._is_node_place(1, tags, (0, 0)) is expected


class TestCountryBoundary:
    """
    The country's own admin_level=2 relation is what keeps the neighbours out.
    """

    class FakeCountry:
        iso2 = 'DK'

    @pytest.fixture
    def importer(self):
        instance = DenmarkImporter.__new__(DenmarkImporter)
        instance.country = self.FakeCountry()
        instance.country_boundary = None
        return instance

    def test_matches_on_the_iso_code(self, importer):
        assert importer._is_country_boundary(
            {'admin_level': '2', 'ISO3166-1': 'DK', 'name': 'Danmark'}) is True

    def test_rejects_a_neighbour(self, importer):
        assert importer._is_country_boundary(
            {'admin_level': '2', 'ISO3166-1': 'SE', 'name': 'Sverige'}) is False

    def test_ignores_lower_levels(self, importer):
        assert importer._is_country_boundary(
            {'admin_level': '4', 'ISO3166-1': 'DK', 'name': 'X'}) is False

    def test_a_name_alone_is_not_enough(self, importer):
        """
        Names in an extract are local and can carry several languages at once --
        "Suomi / Finland", "België / Belgique / Belgien" -- so the code decides.
        """
        assert importer._is_country_boundary(
            {'admin_level': '2', 'name': 'Danmark'}) is False

    def test_accepts_everything_when_no_boundary_was_found(self, importer):
        """
        A missing or broken level-2 relation degrades to the old behaviour
        rather than importing nothing at all.
        """
        from django.contrib.gis.geos import Point
        assert importer._within_country(Point(0, 0)) is True
        assert importer._within_country(None) is True


class TestSharedBase:
    def test_the_four_share_one_implementation(self):
        for importer in (DenmarkImporter, NorwayImporter, FinlandImporter,
                         NetherlandsImporter):
            assert issubclass(importer, AdminLevelImporter)

    def test_the_base_matches_nothing_on_its_own(self):
        """Levels are empty until a country declares them."""
        assert AdminLevelImporter._is_relation_place(1, admin('8'), []) is False


class TestUkraine:
    """The place tag, not the level, says what a Ukrainian boundary is."""

    def test_a_city_at_any_level_is_a_place(self):
        for level in ('8', '9', '10', '11'):
            assert UkraineImporter._is_relation_place(1, admin(level, place='city'), [])

    def test_a_city_raion_at_the_same_level_is_part_of_one(self):
        raion = admin('10', place='borough')
        assert not UkraineImporter._is_relation_place(1, raion, [])
        assert UkraineImporter._is_relation_placesubarea(1, raion, [])

    def test_a_settlement_is_never_also_part_of_one(self):
        assert not UkraineImporter._is_relation_placesubarea(1, admin('9', place='village'), [])

    def test_allotments_are_neither(self):
        plots = admin('10', place='allotments')
        assert not UkraineImporter._is_relation_place(1, plots, [])
        assert not UkraineImporter._is_relation_placesubarea(1, plots, [])

    def test_the_russian_divisions_of_occupied_areas_are_left_out(self):
        for tags in (admin('4', **{'disputed_by': 'UA'}),
                     admin('8', **{'addr:country': 'RU'}),
                     admin('9', place='town', **{'addr:country': 'RU'})):
            assert not UkraineImporter._is_relation_countrysubarea(1, tags, [])
            assert not UkraineImporter._is_relation_place(1, tags, [])

    def test_the_tags_that_tell_them_apart_survive_the_parse(self):
        """The parse drops every tag not on the list; these were not on it."""

        class Relation:
            tags = [type('Tag', (), {'k': k, 'v': v}) for k, v in (
                ('name', 'Республика Крым'), ('admin_level', '4'),
                ('boundary', 'administrative'), ('addr:country', 'RU'),
                ('disputed_by', 'UA'))]

        tags = UkraineImporter._tags_to_dict(Relation)
        assert not UkraineImporter._is_relation_countrysubarea(1, tags, [])

    def test_other_countries_do_not_carry_them(self):
        from django_osm_locations.management.commands.importers.base import BaseImporter

        assert 'disputed_by' not in BaseImporter.whitelist_tags

    def test_the_ukrainian_ones_disputed_by_russia_are_kept(self):
        crimea = admin('4', **{'disputed_by': 'RU', 'is_in:country_code': 'UA'})
        assert UkraineImporter._is_relation_countrysubarea(1, crimea, [])


class TestRegistry:
    """
    Adding a country is one file. The class says which extract it reads and
    which country it is, and everything else follows from that -- no download
    table, no slug table, no migration.
    """

    def test_every_country_is_discovered(self):
        from django_osm_locations.management.commands.importers import known_countries

        countries = [name for name in known_countries() if not name.startswith('us-')]
        assert countries == [
            'albania', 'andorra', 'armenia', 'austria', 'azerbaijan', 'belarus',
            'belgium', 'bosnia-herzegovina', 'bulgaria', 'croatia', 'cyprus',
            'czech-republic', 'denmark', 'estonia', 'finland', 'france', 'georgia',
            'germany', 'greece', 'hungary', 'iceland', 'ireland-and-northern-ireland',
            'isle-of-man', 'italy', 'kosovo', 'latvia', 'liechtenstein', 'lithuania',
            'luxembourg', 'macedonia', 'malta', 'moldova', 'monaco', 'montenegro',
            'netherlands', 'norway', 'poland', 'portugal', 'romania', 'san-marino',
            'serbia', 'slovakia', 'slovenia', 'spain', 'sweden', 'switzerland', 'turkey',
            'ukraine', 'united-kingdom', 'vatican',
        ]

    def test_shared_machinery_is_not_mistaken_for_a_country(self):
        from django_osm_locations.management.commands.importers import registry

        assert 'base' not in registry()
        assert 'nordic' not in registry()

    def test_every_importer_declares_what_it_needs(self):
        from django_osm_locations.management.commands.importers import registry

        for name, importer in registry().items():
            for attribute in ('country_name', 'country_slug', 'iso2', 'iso3', 'un'):
                assert getattr(importer, attribute), '{} has no {}'.format(name, attribute)

    def test_identifiers_are_unique(self):
        from django_osm_locations.management.commands.importers import registry

        # a country imported a part at a time is one country: its states
        # share it, and are counted once
        importers, groups = [], set()
        for importer in registry().values():
            if importer.group:
                if importer.group in groups:
                    continue
                groups.add(importer.group)
            importers.append(importer)
        for attribute in ('country_slug', 'iso2', 'iso3', 'un'):
            values = [getattr(i, attribute) for i in importers]
            assert len(values) == len(set(values)), attribute

    def test_every_index_token_is_unique(self):
        """It names the indexes and the pack; two alike would replace each other."""
        from django_osm_locations.management.commands.importers import registry

        tokens = [i.index_token_for() for i in registry().values()]
        assert len(tokens) == len(set(tokens))

    def test_the_download_url_comes_from_the_class(self):
        from django_osm_locations.management.commands.locations_import import Command

        url = Command()._get_osm_url('denmark')
        assert url.endswith('europe/denmark/denmark-latest.osm.pbf')

    def test_an_extra_extract_is_downloaded_from_its_own_continent(self, tmp_path, settings):
        from django_osm_locations.management.commands.locations_import import Command

        settings.LOCATIONS_DATA_DIR = str(tmp_path)
        (url, path), = Command()._extra_extracts('spain')
        assert url.endswith('/africa/canary-islands/canary-islands-latest.osm.pbf')
        assert path == str(tmp_path / 'canary-islands-latest.osm.pbf')

    def test_most_countries_need_one_extract(self):
        from django_osm_locations.management.commands.locations_import import Command

        assert Command()._extra_extracts('portugal') == []

    def test_a_country_inside_another_extract_downloads_that_one(self, tmp_path, settings):
        """San Marino and the Vatican have no extract; they read Italy's."""
        from django_osm_locations.management.commands.locations_import import Command

        settings.LOCATIONS_DATA_DIR = str(tmp_path)
        for name in ('san-marino', 'vatican'):
            assert Command()._get_osm_url(name).endswith('europe/italy/italy-latest.osm.pbf')
            assert Command()._get_osm_file_path(name) == str(tmp_path / 'italy-latest.osm.pbf')
        assert Command()._get_osm_url('italy').endswith('europe/italy/italy-latest.osm.pbf')

    def test_only_the_countries_inside_another_cut_their_corner(self):
        from django_osm_locations.management.commands.importers import registry

        cut = sorted(name for name, imp in registry().items() if imp.extract_bbox)
        assert cut == ['san-marino', 'vatican']

    def test_asia_is_downloaded_from_asia(self):
        from django_osm_locations.management.commands.locations_import import Command

        assert Command()._get_osm_url('armenia').endswith('asia/armenia/armenia-latest.osm.pbf')

    def test_an_unknown_name_is_simply_absent(self):
        from django_osm_locations.management.commands.importers import get_importer

        assert get_importer('atlantis') is None


class TestUnitedKingdom:
    """
    The UK is admin_level 2 with ISO3166-1 GB, while England, Scotland, Wales
    and Northern Ireland are admin_level 4 with subdivision codes -- countries
    constitutionally, subdivisions in the data.
    """

    def test_the_four_nations_are_divisions_not_countries(self):
        england = admin('4', **{'ISO3166-2': 'GB-ENG'})
        assert UnitedKingdomImporter._is_relation_countrysubarea(1, england, []) is True
        assert UnitedKingdomImporter._is_relation_place(1, england, []) is False

    def test_three_tiers_of_division(self):
        """Nations at 4, metropolitan counties at 5, counties at 6."""
        for level in ('4', '5', '6'):
            assert UnitedKingdomImporter._is_relation_countrysubarea(1, admin(level), []) is True

    def test_northern_irish_districts_are_divisions_not_places(self):
        """
        Level 7 is Northern Ireland's eleven districts and nothing else, and a
        district is a division in the same sense as an English county.

        They were places until Belfast showed what that cost: Belfast City
        District, a boundary with no population, stood beside Belfast, a node
        with 333,000 people and no border, and no merge rule could join them
        because the names differ. Northern Irish settlements come from
        ``place=*`` nodes regardless, so nothing is lost by moving 7.
        """
        assert UnitedKingdomImporter._is_relation_countrysubarea(1, admin('7'), []) is True
        assert UnitedKingdomImporter._is_relation_place(1, admin('7'), []) is False

    def test_districts_elsewhere_in_the_uk_are_places(self):
        assert UnitedKingdomImporter._is_relation_place(1, admin('8'), []) is True

    def test_civil_parishes_are_below_a_place(self):
        assert UnitedKingdomImporter._is_relation_placesubarea(1, admin('10'), []) is True


class TestFrance:
    def test_regions_and_departements_are_divisions(self):
        for level in ('4', '6'):
            assert FranceImporter._is_relation_countrysubarea(1, admin(level), []) is True

    def test_communes_are_places(self):
        assert FranceImporter._is_relation_place(1, admin('8'), []) is True

    def test_german_tiers_along_the_rhine_are_left_out(self):
        """
        Levels 5 and 7 in the France extract are Regierungsbezirke and
        Verbandsgemeinden, not anything French.
        """
        for level in ('5', '7'):
            assert FranceImporter._is_relation_countrysubarea(1, admin(level), []) is False
            assert FranceImporter._is_relation_place(1, admin(level), []) is False


@pytest.mark.django_db
class TestUnitedKingdomAfterImport:
    """
    Level 7 moved from places to divisions, and nothing is deleted on import.

    A relation that was a place under the old levels and is a country subarea
    under the new ones therefore has a row in both tables. The subarea is the
    live one.
    """

    @pytest.fixture
    def importer(self):
        from unittest import mock

        from django_osm_locations.models import Country

        instance = UnitedKingdomImporter.__new__(UnitedKingdomImporter)
        instance.country = Country.objects.create(
            name='United Kingdom', slug='united-kingdom', iso2='GB', iso3='GBR', un=826,
        )
        instance.show_progress = False
        return instance

    def test_a_place_left_over_from_the_old_levels_is_retired(self, importer):
        from django_osm_locations.models import CountrySubarea, Place

        CountrySubarea.objects.create(name='Belfast City District', relation_osm_id=19414244)
        stale = Place.objects.create(name='Belfast City District', relation_osm_id=19414244)

        importer.after_import()

        stale.refresh_from_db()
        assert stale.is_merged is True

    def test_the_settlement_itself_is_untouched(self, importer):
        """Belfast the node stays: it is the place people search for."""
        from django_osm_locations.models import CountrySubarea, Place

        CountrySubarea.objects.create(name='Belfast City District', relation_osm_id=19414244)
        belfast = Place.objects.create(name='Belfast', node_osm_id=1418701024, population=333000)

        importer.after_import()

        belfast.refresh_from_db()
        assert belfast.is_merged is False

    def test_places_sharing_no_relation_are_untouched(self, importer):
        from django_osm_locations.models import CountrySubarea, Place

        CountrySubarea.objects.create(name='Belfast City District', relation_osm_id=19414244)
        other = Place.objects.create(name='Lisburn', relation_osm_id=999)

        importer.after_import()

        other.refresh_from_db()
        assert other.is_merged is False



class TestUnitedStates:
    """53 parts imported apart, searched as one country."""

    def test_every_part_is_in_the_group(self):
        from django_osm_locations.management.commands.importers import group_members

        members = group_members('united-states')
        assert len(members) == 53
        assert 'us-california' in members and 'us-puerto-rico' in members

    def test_the_group_name_imports_every_state(self):
        from django_osm_locations.management.commands.importers import importer_or_group

        assert len(importer_or_group('united-states')) == 53
        assert importer_or_group('poland') == ['poland']
        assert importer_or_group('atlantis') == []

    def test_a_state_has_its_own_token_and_shares_the_country(self):
        from django_osm_locations.management.commands.importers import get_importer

        california = get_importer('us-california')
        texas = get_importer('us-texas')
        assert california.index_token_for() == 'us-ca'
        assert texas.index_token_for() == 'us-tx'
        assert (california.country_slug, california.iso2) == (texas.country_slug, texas.iso2) \
            == ('united-states', 'US')

    def test_the_state_of_georgia_is_not_the_country(self, tmp_path, settings):
        from django_osm_locations.management.commands.locations_import import Command

        settings.LOCATIONS_DATA_DIR = str(tmp_path)
        assert Command()._get_osm_url('us-georgia').endswith('north-america/us/georgia/georgia-latest.osm.pbf')
        assert Command()._get_osm_url('georgia').endswith('europe/georgia/georgia-latest.osm.pbf')
        assert Command()._get_osm_file_path('us-georgia') != Command()._get_osm_file_path('georgia')

    def test_the_border_filter_is_the_state(self):
        from django_osm_locations.management.commands.importers import get_importer

        importer = get_importer('us-wyoming').__new__(get_importer('us-wyoming'))
        assert importer._is_country_boundary({'admin_level': '4', 'ISO3166-2': 'US-WY'})
        assert not importer._is_country_boundary({'admin_level': '4', 'ISO3166-2': 'US-CO'})
        assert not importer._is_country_boundary({'admin_level': '2', 'ISO3166-1': 'US'})

    def test_the_state_code_survives_the_parse(self):
        from django_osm_locations.management.commands.importers import get_importer

        assert 'ISO3166-2' in get_importer('us-wyoming').whitelist_tags

    def test_a_census_designated_place_is_a_place(self):
        from django_osm_locations.management.commands.importers import get_importer

        importer = get_importer('us-virginia')
        assert importer._is_relation_place(
            1, {'boundary': 'census', 'name': 'Arlington', 'place': 'locality'}, [])
        assert not importer._is_relation_place(
            1, {'boundary': 'census', 'name': 'Jackson Hole Census County Division',
                'place': 'locality', 'border_type': 'census_county_division'}, [])
        assert 'border_type' in importer.whitelist_tags
        assert importer._is_relation_place(1, admin('8'), [])
        assert not importer._is_relation_place(1, admin('6'), [])
        assert importer._is_relation_countrysubarea(1, admin('6'), [])


class TestCitiesAtDivisionLevels:
    """
    A city mapped as a region is a place, not a division, as Germany's de:place=city ones are.

    Praha, București and Kyiv are regions at 4, Austria's Statutarstädte Bezirke at 6; with no
    municipality's boundary of their own, their streets were in no place: Wien's 6,779, Graz's
    1,768, București's 4,214 street documents.
    """

    @pytest.mark.parametrize('importer,tags', [
        (CzechiaImporter, admin('4', name='Praha', place='city')),
        (RomaniaImporter, admin('4', name='București', place='city')),
        (UkraineImporter, admin('4', name='Київ', place='city')),
        (AustriaImporter, admin('4', name='Wien', **{'ref:at:gkz': '90001'})),
        (AustriaImporter, admin('6', name='Graz', **{'ref:at:gkz': '60101'})),
        (UkraineImporter, admin('4', name='Севастополь', disputed_by='RU',
                                official_status='uk:місто зі спеціальним статусом')),
        (BelarusImporter, admin('4', name='Мінск', place='city')),
        (BelarusImporter, admin('6', name='Магілёў', place='city')),
        (BelarusImporter, admin('6', name='Жодзіна', place='town')),
    ])
    def test_a_city_at_a_division_level_is_a_place(self, importer, tags):
        assert importer._is_relation_place(1, tags, [])
        assert not importer._is_relation_countrysubarea(1, tags, [])

    @pytest.mark.parametrize('importer,tags', [
        (CzechiaImporter, admin('4', name='Středočeský kraj')),
        (RomaniaImporter, admin('4', name='Ilfov')),
        (UkraineImporter, admin('4', name='Київська область')),
        (AustriaImporter, admin('4', name='Niederösterreich', **{'ref:at:gkz': '3'})),
        (AustriaImporter, admin('6', name='Bezirk Voitsberg', **{'ref:at:gkz': '616'})),
        # its boundary is the centre alone, and Baku's rayons lie beside it
        (AzerbaijanImporter, admin('6', name='Bakı', place='city')),
        (BelarusImporter, admin('4', name='Магілёўская вобласць')),
        (BelarusImporter, admin('6', name='Магілёўскі раён')),
        # a town's council at 8 is territory, as a sel'savet is
        (BelarusImporter, admin('8', name='Орша', place='town')),
    ])
    def test_a_region_stays_a_division(self, importer, tags):
        assert importer._is_relation_countrysubarea(1, tags, [])
        assert not importer._is_relation_place(1, tags, [])

    def test_only_where_a_country_says_so(self):
        """Sweden names no such level: a place=city on a län is still a län."""
        lan = admin('4', name='Stockholms län', place='city')
        assert SwedenImporter._is_relation_countrysubarea(1, lan, [])
        assert not SwedenImporter._is_relation_place(1, lan, [])

    def test_a_russian_city_division_stays_out(self):
        tags = admin('4', name='Севастополь', place='city', disputed_by='UA')
        assert not UkraineImporter._is_relation_place(1, tags, [])
        assert not UkraineImporter._is_relation_countrysubarea(1, tags, [])

    def test_the_tags_that_tell_them_apart_are_kept(self):
        assert 'ref:at:gkz' in AustriaImporter.whitelist_tags
        assert 'official_status' in UkraineImporter.whitelist_tags
        assert 'place' in CzechiaImporter.whitelist_tags

    @pytest.mark.parametrize('importer', [AustriaImporter, BelarusImporter, CzechiaImporter,
                                          RomaniaImporter, UkraineImporter])
    def test_the_city_counts_as_a_region_and_a_municipality(self, importer):
        tiers = importer.coverage_tiers()
        assert ('place', (4,)) in tiers['regions']
        assert any(model == 'place' and 4 in levels for model, levels in tiers['municipalities'])
