"""
A country's names in other languages come from its admin_level=2 relation.

The Country row is made from what the importer declares, a name and a slug,
and the relation was read for its border alone: no country had a
translation, so every path began with the country as the extract names it --
"Ísland" asked in English -- and "Irlandia" did not find Ireland.
"""
import io
import contextlib

import pytest

from django_osm_locations.management.commands.importers.base import BaseImporter
from django_osm_locations.models import Country

osmium = pytest.importorskip('osmium')

pytestmark = pytest.mark.django_db


@pytest.fixture
def country():
    return Country.objects.create(iso2='XQ', iso3='XQX', un=999, name='Ísland', slug='island-xq')


def importer_for(country, tags=None):
    instance = BaseImporter.__new__(BaseImporter)
    instance.country = country
    instance.country_boundary_tags = tags
    return instance


def update(instance):
    with contextlib.redirect_stdout(io.StringIO()):
        instance.do_update_country_names()


class TestCountryNames:
    def test_the_relations_translations_become_the_countrys(self, country):
        update(importer_for(country, {'name': 'Ísland', 'name:en': 'Iceland', 'name:pl': 'Islandia',
                                      'name:de': 'Island', 'admin_level': '2'}))
        country.refresh_from_db()
        assert country.names == {'en': 'Iceland', 'pl': 'Islandia', 'de': 'Island'}

    def test_grammar_is_not_a_language(self, country):
        update(importer_for(country, {'name:en': 'Iceland', 'name:genitive': 'Íslands',
                                      'name:lij': 'Islanda', 'admin_level': '2'}))
        country.refresh_from_db()
        assert country.names == {'en': 'Iceland', 'lij': 'Islanda'}

    def test_a_translation_only_the_row_has_is_kept(self, country):
        country.names = {'en': 'Old Iceland', 'xx': 'Kept'}
        country.save(update_fields=['names'])
        update(importer_for(country, {'name:en': 'Iceland', 'admin_level': '2'}))
        country.refresh_from_db()
        assert country.names == {'en': 'Iceland', 'xx': 'Kept'}

    def test_not_from_a_states_relation(self, country):
        """A state of the United States is imported with its own relation as the border."""
        update(importer_for(country, {'name': 'California', 'name:en': 'California', 'admin_level': '4',
                                      'ISO3166-2': 'US-CA'}))
        country.refresh_from_db()
        assert not country.names

    def test_no_other_languages_latin_letters_where_its_own_are_latin(self, country):
        """Ísland in en-GB, with no translation, was given name:ja-Latn."""
        update(importer_for(country, {'name': 'Ísland', 'name:en': 'Iceland', 'name:ja-Latn': 'Aisurando',
                                      'name:sr-Latn': 'Island', 'admin_level': '2'}))
        country.refresh_from_db()
        assert country.names == {'en': 'Iceland'}

    def test_but_kept_where_its_own_are_not(self):
        georgia = Country.objects.create(iso2='XG', iso3='XGX', un=998, name='საქართველო', slug='xg')
        update(importer_for(georgia, {'name': 'საქართველო', 'name:en': 'Georgia',
                                      'name:ka-Latn': 'Sakartvelo', 'admin_level': '2'}))
        georgia.refresh_from_db()
        assert georgia.names == {'en': 'Georgia', 'ka-Latn': 'Sakartvelo'}

    def test_and_where_they_are_in_a_script_not_romanized(self):
        """Hebrew is no Latin, though romanize leaves it as it is."""
        israel = Country.objects.create(iso2='XH', iso3='XHX', un=997, name='ישראל', slug='xh')
        update(importer_for(israel, {'name': 'ישראל', 'name:en': 'Israel',
                                     'name:he-Latn': 'Yisra\'el', 'admin_level': '2'}))
        israel.refresh_from_db()
        assert israel.names == {'en': 'Israel', 'he-Latn': "Yisra'el"}

    @pytest.mark.parametrize('tags', [None, {}, {'name': 'Ísland', 'admin_level': '2'}])
    def test_no_relation_or_no_translation_leaves_the_row(self, country, tags):
        country.names = {'en': 'Iceland'}
        country.save(update_fields=['names'])
        update(importer_for(country, tags))
        country.refresh_from_db()
        assert country.names == {'en': 'Iceland'}


def write_extract(path, relations):
    writer = osmium.SimpleWriter(str(path))
    writer.add(osmium.osm.mutable.Node(id=1, version=1, location=(0.0, 0.0)))
    writer.add(osmium.osm.mutable.Node(id=2, version=1, location=(1.0, 0.0)))
    writer.add(osmium.osm.mutable.Way(id=10, version=1, nodes=[1, 2]))
    for relation in relations:
        writer.add(relation)
    writer.close()
    return str(path)


class TestReadFromTheExtract:
    def test_the_country_relations_tags_are_kept(self, country, tmp_path):
        Relation = osmium.osm.mutable.Relation
        path = write_extract(tmp_path / 'xq.osm.pbf', [
            Relation(id=100, version=1, members=[('w', 10, 'outer')], tags={
                'type': 'boundary', 'boundary': 'administrative', 'admin_level': '2',
                'ISO3166-1': 'XQ', 'name': 'Ísland', 'name:en': 'Iceland'}),
            # a neighbour's border in the same extract
            Relation(id=200, version=1, members=[('w', 10, 'outer')], tags={
                'type': 'boundary', 'boundary': 'administrative', 'admin_level': '2',
                'ISO3166-1': 'GL', 'name': 'Kalaallit Nunaat', 'name:en': 'Greenland'}),
        ])
        instance = BaseImporter(country.slug, path, show_progress=False)
        with contextlib.redirect_stdout(io.StringIO()):
            instance._parse_relations()
        assert instance.country_boundary_tags['name:en'] == 'Iceland'
        update(instance)
        country.refresh_from_db()
        assert country.names == {'en': 'Iceland'}
