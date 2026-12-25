"""
Serving names in the language the caller asked for.

OSM carries translations as ``name:<lang>``, and coverage runs opposite to row
count: a country relation has 200-270, a voivodeship about 95, while 7-10% of
places and 0.5% of streets have any at all. The rows people most want
translated are the ones that carry translations.
"""
import pytest

from django_osm_locations.api.localize import (
    LEVEL_TO_INDEX,
    ancestor_keys,
    apply_language,
    fetch_ancestor_names,
    localized_name,
    pack_of,
    packs_of,
    translate,
)
from django_osm_locations.management.commands.importers.base import (
    NON_LANGUAGE_NAME_KEYS,
    BaseImporter,
    language_names,
)
from django_osm_locations.search.indexes import (
    BASE_PROPERTIES, flatten_ancestry, names_all, place_names, without_own_name,
)
from tests.fake_cluster import FakeCluster


class TestGrammarIsNotALanguage:
    """
    ``name:genitive`` is the most common ``name:*`` tag in the Poland extract
    -- 49,118 of them, ahead of every real language. Taking everything after
    the colon would index Polish noun declensions as locales.
    """

    def test_a_declension_is_not_a_locale(self):
        assert language_names({'name:genitive': 'Niemiec'}) == {}

    @pytest.mark.parametrize('suffix', ['genitive', 'prefix', 'adjective',
                                        'etymology', 'start_date', 'wikipedia'])
    def test_every_known_impostor_is_rejected(self, suffix):
        assert language_names({'name:{}'.format(suffix): 'x'}) == {}
        assert suffix in NON_LANGUAGE_NAME_KEYS

    def test_real_languages_survive(self):
        assert language_names({
            'name': 'Deutschland', 'name:pl': 'Niemcy', 'name:en': 'Germany',
        }) == {'pl': 'Niemcy', 'en': 'Germany'}

    def test_a_script_or_region_subtag_is_a_language(self):
        assert language_names({'name:zh-Hant': '德國'}) == {'zh-Hant': '德國'}

    def test_something_unrecognised_is_skipped_rather_than_guessed(self):
        assert language_names({'name:some_new_convention': 'x'}) == {}

    def test_an_empty_translation_is_not_stored(self):
        assert language_names({'name:pl': ''}) == {}


class TestTheParserKeepsThem:
    """
    They cannot be whitelisted by name -- there are 380 such keys in the
    Poland extract -- so the filter has to be a predicate.
    """

    def test_a_language_name_survives_the_tag_filter(self):
        assert BaseImporter._wanted_tag('name:pl') is True

    def test_grammar_is_dropped_before_it_is_ever_cached(self):
        assert BaseImporter._wanted_tag('name:genitive') is False

    def test_the_plain_name_still_survives(self):
        assert BaseImporter._wanted_tag('name') is True

    def test_unrelated_tags_are_still_dropped(self):
        assert BaseImporter._wanted_tag('surface') is False

    def test_the_filter_removes_what_it_should(self):
        tags = {'name': 'x', 'name:pl': 'y', 'name:genitive': 'z', 'surface': 'asphalt'}
        BaseImporter._tag_filter(tags)
        assert tags == {'name': 'x', 'name:pl': 'y'}


class TestIndexShape:
    def test_translations_are_stored_but_not_indexed(self):
        """
        A country carries 200-270 of them; neither 270 mapping fields nor 270
        inverted-index entries per country would earn their keep.
        """
        assert BASE_PROPERTIES['names'] == {'type': 'object', 'enabled': False}

    def test_one_searchable_field_holds_every_language(self):
        assert BASE_PROPERTIES['names_all']['type'] == 'text'
        assert BASE_PROPERTIES['names_all']['analyzer'] == 'location_prefix'

    def test_one_value_per_translation(self):
        """Joined into one string, "Warsaw" was one word of Warszawa's 200 names."""
        names = {'en': 'Warsaw', 'de': 'Warschau', 'nl': 'Warschau', 'fr': 'Varsovie', 'sv': ''}
        assert names_all(names) == ['Varsovie', 'Warsaw', 'Warschau']

    @pytest.mark.parametrize('names', [None, {}, {'en': ''}])
    def test_none_without_translations(self, names):
        assert names_all(names) is None

    def test_a_whole_translation_and_each_word_of_one_without_norms(self):
        """How many translations a place has must not count against it."""
        fields = BASE_PROPERTIES['names_all']['fields']
        assert fields['exact'] == {'type': 'text', 'analyzer': 'location_exact', 'norms': False}
        assert fields['words'] == {'type': 'text', 'analyzer': 'location_prefix_search',
                                   'norms': False}

    @pytest.mark.parametrize('field', ['name', 'ancestry_names'])
    def test_whole_words_beside_the_prefixes(self, field):
        """"Lublin" whole is not the start of Lubliniec."""
        assert BASE_PROPERTIES[field]['analyzer'] == 'location_prefix'
        assert BASE_PROPERTIES[field]['fields']['words'] == {
            'type': 'text', 'analyzer': 'location_prefix_search'}

    def test_the_places_among_the_ancestors_in_whole_words(self):
        """Madrid the city, apart from Comunidad de Madrid round it."""
        assert BASE_PROPERTIES['place_names'] == {'type': 'text', 'analyzer': 'location_prefix_search'}
        entries = [{'level': 'country', 'name': 'España'},
                   {'level': 'countrysubarea', 'name': 'Comunidad de Madrid'},
                   {'level': 'place', 'name': 'Madrid'},
                   {'level': 'placesubarea', 'name': 'Centro'}]
        assert place_names(entries) == ['Madrid']
        assert place_names(entries[:2]) is None


class TestADistrictsOwnNameAbove:
    """
    Mülheim's Holthausen lies in Menden-Holthausen: searched, the district
    above is Menden, so the word typed for the district is found in its name.
    """

    @pytest.mark.parametrize('name, own, searched', [
        ('Menden-Holthausen', 'Holthausen', 'Menden'),
        ('Krzyki-Partynice', 'krzyki', 'Partynice'),
        ('Biskupin-Sępolno-Dąbie-Bartoszowice', 'Biskupin', 'Sępolno-Dąbie-Bartoszowice'),
        ('Gartenstadt, Wendelhöfen', 'Gartenstadt', 'Wendelhöfen'),
        ('Łódź-Widzew', 'Widzew', 'Łódź'),
        ('Holthausen', 'Holthausen', 'Holthausen'),          # the name and nothing more stays
        ('Holthausener Mark', 'Holthausen', 'Holthausener Mark'),  # not a whole word of it
        ('Rechtsruhr-Süd', 'Holthausen', 'Rechtsruhr-Süd'),
    ])
    def test_the_name_taken_out(self, name, own, searched):
        assert without_own_name(name, own) == searched

    def test_only_the_districts_above_and_only_what_is_searched(self):
        entries = [{'level': 'countrysubarea', 'slug': 'regierungsbezirk-dusseldorf',
                    'name': 'Regierungsbezirk Düsseldorf'},
                   {'level': 'place', 'slug': 'holthausen', 'name': 'Holthausen'},
                   {'level': 'placesubarea', 'slug': 'menden-holthausen', 'name': 'Menden-Holthausen'}]
        kept, slugs, names = flatten_ancestry(entries, own_name='Holthausen')
        assert names == ['Regierungsbezirk Düsseldorf', 'Holthausen', 'Menden']
        assert kept == entries
        assert slugs == ['regierungsbezirk-dusseldorf', 'holthausen', 'menden-holthausen']
        assert flatten_ancestry(entries)[2] == [e['name'] for e in entries]


class TestDisplay:
    def test_the_asked_for_language_wins(self):
        assert localized_name({'name': 'Deutschland', 'names': {'pl': 'Niemcy'}}, 'pl') == 'Niemcy'

    def test_an_untranslated_name_falls_back(self):
        """0.5% of streets have any translation at all."""
        assert localized_name({'name': 'Abbey Road', 'names': {}}, 'pl') == 'Abbey Road'

    def test_no_language_asked_for_changes_nothing(self):
        assert localized_name({'name': 'Danmark', 'names': {'pl': 'Dania'}}, None) == 'Danmark'


class TestAncestry:
    def _hit(self):
        return {
            'name': 'Birmingham', 'names': {'pl': 'Birmingham'},
            'ancestry': [
                {'level': 'country', 'slug': 'united-kingdom', 'name': 'United Kingdom'},
                {'level': 'countrysubarea', 'slug': 'england', 'name': 'England'},
            ],
            'ancestry_names': ['United Kingdom', 'England'],
        }

    def test_ancestors_are_collected_once_each(self):
        """Twenty streets in one town share its place, subarea and country."""
        hits = [self._hit(), self._hit()]
        assert ancestor_keys(hits) == {
            ('countries', None, 'united-kingdom'), ('country-subareas', None, 'england'),
        }
        assert ancestor_keys(hits, ['gb', 'gb']) == {
            ('countries', 'gb', 'united-kingdom'), ('country-subareas', 'gb', 'england'),
        }

    def test_every_level_maps_to_an_index(self):
        from django_osm_locations.search.indexes import INDEXES
        assert set(LEVEL_TO_INDEX.values()) <= set(INDEXES)

    def test_ancestry_is_translated(self):
        hits = [self._hit()]
        apply_language(hits, 'pl', {
            ('countries', None, 'united-kingdom'): 'Wielka Brytania',
            ('country-subareas', None, 'england'): 'Anglia',
        })
        assert hits[0]['ancestry_names'] == ['Wielka Brytania', 'Anglia']

    def test_an_untranslated_ancestor_keeps_its_name(self):
        hits = [self._hit()]
        apply_language(hits, 'pl', {('countries', None, 'united-kingdom'): 'Wielka Brytania'})
        assert hits[0]['ancestry_names'] == ['Wielka Brytania', 'England']

    def test_slugs_are_identifiers_and_do_not_move(self):
        hits = [self._hit()]
        apply_language(hits, 'pl', {('countries', None, 'united-kingdom'): 'Wielka Brytania'})
        assert [e['slug'] for e in hits[0]['ancestry']] == ['united-kingdom', 'england']

    def test_without_a_language_nothing_is_touched(self):
        hits = [self._hit()]
        before = hits[0]['ancestry_names'][:]
        apply_language(hits, None, {})
        assert hits[0]['ancestry_names'] == before


class TestAnAddressKeepsItsName:
    """
    With lang=pl "Marszałkowska 81" came back as "Żabka": an address carries
    the translations of whatever was mapped at it, and they are not its name.
    """

    def _address(self):
        return {'type': 'addresses', 'name': 'Marszałkowska 81', 'names': {'pl': 'Żabka'},
                'ancestry': [{'level': 'country', 'slug': 'polska', 'name': 'Polska'}]}

    def test_it_is_not_renamed(self):
        hit = self._address()
        apply_language([hit], 'pl', {})
        assert hit['name'] == 'Marszałkowska 81'

    def test_its_ancestry_is_still_translated(self):
        hit = self._address()
        apply_language([hit], 'en', {('countries', None, 'polska'): 'Poland'})
        assert hit['name'] == 'Marszałkowska 81'
        assert hit['ancestry_names'] == ['Poland']

    def test_anything_else_is(self):
        hit = {'type': 'streets', 'name': 'Marszałkowska', 'names': {'en': 'Marshal Street'}}
        apply_language([hit], 'en', {})
        assert hit['name'] == 'Marshal Street'


@pytest.fixture
def empty_cache():
    from django.core.cache import cache

    cache.clear()
    yield
    cache.clear()


@pytest.mark.usefixtures('empty_cache')
class TestAncestorNamesAreRemembered:
    """
    An ancestor's document is read whole to give its names, border and all,
    and Poland is an ancestor of every hit in Poland: lang=pl took the median
    suggestion from 10 ms to 190 ms.
    """

    KEYS = {('countries', 'pl', 'polska'), ('places', 'pl', 'krakow')}
    DOCS = {('countries', 'pl'): {'polska': {'names': {'en': 'Poland', 'de': 'Polen'}}},
            ('places', 'pl'): {'krakow': {'names': {'de': 'Krakau'}}}}

    def test_asked_once(self):
        client = FakeCluster(self.DOCS)
        first = fetch_ancestor_names(client, self.KEYS, 'en', 'p')
        second = fetch_ancestor_names(client, self.KEYS, 'en', 'p')
        assert first == second == {('countries', 'pl', 'polska'): 'Poland'}
        # one request, an index each, the first time only
        assert client.requests == 1 and len(client.asked) == 2

    def test_an_ancestor_without_a_translation_is_remembered_as_that(self):
        client = FakeCluster(self.DOCS)
        fetch_ancestor_names(client, {('places', 'pl', 'krakow')}, 'en', 'p')
        assert fetch_ancestor_names(client, {('places', 'pl', 'krakow')}, 'en', 'p') == {}
        assert client.requests == 1

    def test_only_what_is_not_known_is_asked(self):
        client = FakeCluster(self.DOCS)
        fetch_ancestor_names(client, {('countries', 'pl', 'polska')}, 'de', 'p')
        found = fetch_ancestor_names(client, self.KEYS, 'de', 'p')
        assert found == {('countries', 'pl', 'polska'): 'Polen', ('places', 'pl', 'krakow'): 'Krakau'}
        assert client.asked == [('p-countries', ['polska']), ('p-places', ['krakow'])]

    def test_each_language_and_each_prefix_on_its_own(self):
        client = FakeCluster(self.DOCS)
        assert fetch_ancestor_names(client, {('countries', 'pl', 'polska')}, 'en', 'p') == {
            ('countries', 'pl', 'polska'): 'Poland'}
        assert fetch_ancestor_names(client, {('countries', 'pl', 'polska')}, 'de', 'p') == {
            ('countries', 'pl', 'polska'): 'Polen'}
        fetch_ancestor_names(client, {('countries', 'pl', 'polska')}, 'de', 'other')
        assert client.requests == 3

    def test_a_failure_is_not_remembered(self):
        broken = FakeCluster(self.DOCS, fail=True)
        assert fetch_ancestor_names(broken, {('countries', 'pl', 'polska')}, 'en', 'p') == {}
        working = FakeCluster(self.DOCS)
        assert fetch_ancestor_names(working, {('countries', 'pl', 'polska')}, 'en', 'p') == {
            ('countries', 'pl', 'polska'): 'Poland'}

    def test_no_timeout_asks_each_time(self, settings):
        settings.LOCATIONS_ANCESTOR_NAMES_CACHE_TIMEOUT = 0
        client = FakeCluster(self.DOCS)
        fetch_ancestor_names(client, {('countries', 'pl', 'polska')}, 'en', 'p')
        fetch_ancestor_names(client, {('countries', 'pl', 'polska')}, 'en', 'p')
        assert client.requests == 2


def street(pack_place, country='canada'):
    return {'type': 'streets', 'name': 'Dundas Street', 'names': {},
            'ancestry': [{'level': 'country', 'slug': country, 'name': country.title()},
                         {'level': 'place', 'slug': pack_place, 'name': pack_place.title()}]}


@pytest.mark.usefixtures('empty_cache')
class TestAnAncestorIsAskedOfItsOwnPack:
    """
    A slug is unique per type within a pack, not across the packs loaded
    together: asked of every pack, London, Ontario was named "Londyn" for
    London, England, and Moscow, Pennsylvania for Moscow, Idaho.
    """

    DOCS = {
        ('places', 'gb'): {'london': {'name': 'London', 'names': {'pl': 'Londyn'}}},
        ('places', 'ca'): {'london': {'name': 'London', 'names': {}}},
        ('countries', 'ca'): {'canada': {'name': 'Canada', 'names': {'pl': 'Kanada'}}},
        ('countries', 'gb'): {'united-kingdom': {'name': 'United Kingdom', 'names': {'pl': 'Wielka Brytania'}}},
        ('places', 'us-id'): {'moscow': {'name': 'Moscow', 'names': {'pl': 'Moscow (Idaho)'}}},
        ('places', 'us-pa'): {'moscow': {'name': 'Moscow', 'names': {}}},
        ('countries', 'us'): {'united-states': {'name': 'United States', 'names': {'pl': 'Stany Zjednoczone'}}},
    }

    def test_the_pack_of_a_concrete_index(self):
        # from its name alone: the API asks nothing of the cluster but searches
        assert pack_of('p-places-us-pa-20261219192808', 'p') == 'us-pa'
        assert pack_of('p-place-subareas-gb-20261219192808', 'p') == 'gb'
        assert pack_of('p-places-20261219192808', 'p') == ''
        assert pack_of('q-places-gb-20261219192808', 'p') is None
        assert packs_of('p', ['p-streets-ca-1', None, 'other']) == ['ca', None, None]

    def test_us_is_not_us_pa(self):
        # the us pack's countries, and not a state's whose token starts so
        client = FakeCluster({('places', 'us'): {'x': {'names': {'pl': 'US'}}},
                              ('places', 'us-pa'): {'x': {'names': {'pl': 'PA'}}}})
        assert fetch_ancestor_names(client, {('places', 'us', 'x'), ('places', 'us-pa', 'x')}, 'pl', 'p') == {
            ('places', 'us', 'x'): 'US', ('places', 'us-pa', 'x'): 'PA'}

    def test_london_ontario_is_not_londyn(self):
        client = FakeCluster({**self.DOCS, ('streets', 'ca'): {}, ('streets', 'gb'): {}})
        ontario, england = street('london'), street('london', 'united-kingdom')
        translate(client, [ontario, england],
                  [client.concrete('streets', 'ca'), client.concrete('streets', 'gb')], 'pl', 'p')
        assert ontario['ancestry_names'] == ['Kanada', 'London']
        assert england['ancestry_names'] == ['Wielka Brytania', 'Londyn']
        assert client.requests == 1

    def test_moscow_pennsylvania_is_not_named_for_idaho(self):
        # the country of a state is the us pack's, asked of it next
        client = FakeCluster({**self.DOCS, ('streets', 'us-pa'): {}})
        hit = street('moscow', 'united-states')
        translate(client, [hit], [client.concrete('streets', 'us-pa')], 'pl', 'p')
        assert hit['ancestry_names'] == ['Stany Zjednoczone', 'Moscow']
        # in the one request: the us pack asked beside the state's
        assert client.requests == 1

    def test_one_its_pack_lacks_is_not_lent_by_another(self):
        # Ontario's places without its London: not England's name for it
        docs = {key: value for key, value in self.DOCS.items() if key != ('places', 'ca')}
        client = FakeCluster(docs)
        assert fetch_ancestor_names(client, {('places', 'ca', 'london')}, 'pl', 'p') == {}
        assert client.requests == 1
        # and remembered as that
        assert fetch_ancestor_names(client, {('places', 'ca', 'london')}, 'pl', 'p') == {}
        assert client.requests == 1

    def test_another_countrys_red_index_takes_nothing(self):
        client = FakeCluster({**self.DOCS, ('places', 'de'): {'berlin': {'names': {}}}}, broken={'de'})
        assert fetch_ancestor_names(client, {('places', 'gb', 'london')}, 'pl', 'p') == {
            ('places', 'gb', 'london'): 'Londyn'}

    def test_its_own_red_index_is_not_remembered(self):
        client = FakeCluster(self.DOCS, broken={'gb'})
        assert fetch_ancestor_names(client, {('places', 'gb', 'london')}, 'pl', 'p') == {}
        client.broken.clear()
        assert fetch_ancestor_names(client, {('places', 'gb', 'london')}, 'pl', 'p') == {
            ('places', 'gb', 'london'): 'Londyn'}

    def test_a_shard_that_never_answered(self):
        # counted in the total, neither successful nor failed: any pack's, so nothing is used
        client = FakeCluster(self.DOCS, silent={'gb'})
        keys = {('places', 'gb', 'london'), ('places', None, 'london')}
        assert fetch_ancestor_names(client, keys, 'pl', 'p') == {}
        client.silent.clear()
        assert fetch_ancestor_names(client, keys, 'pl', 'p') == {('places', 'gb', 'london'): 'Londyn'}
        assert client.requests == 2

    def test_its_own_document_whatever_else_did_not_answer(self):
        # a red index elsewhere, counted and not named: London is England's own all the same
        client = FakeCluster({**self.DOCS, ('places', 'de'): {'berlin': {'names': {}}},
                              ('countries', 'de'): {'germany': {'names': {}}}}, silent={'de'})
        keys = {('places', 'gb', 'london'), ('countries', 'us-pa', 'united-states'), ('places', 'ca', 'nowhere')}
        assert fetch_ancestor_names(client, keys, 'pl', 'p') == {('places', 'gb', 'london'): 'Londyn'}
        # remembered; what the packs lack, or the us pack's, asked again
        assert fetch_ancestor_names(client, {('places', 'gb', 'london')}, 'pl', 'p') == {
            ('places', 'gb', 'london'): 'Londyn'}
        assert client.requests == 1
        client.silent.clear()
        assert fetch_ancestor_names(client, keys, 'pl', 'p') == {
            ('places', 'gb', 'london'): 'Londyn', ('countries', 'us-pa', 'united-states'): 'Stany Zjednoczone'}
        assert client.requests == 2

    def test_a_page_of_many_packs_asks_in_parts(self):
        from django_osm_locations.api.localize import MAX_INCLUDE

        packs = ['us-s{:03d}'.format(n) for n in range(200)]
        docs = {('places', pack): {'springfield': {'names': {'pl': pack}}} for pack in packs}
        client = FakeCluster(docs, prefix='a-long-prefix-of-a-site')
        found = fetch_ancestor_names(client, {('places', pack, 'springfield') for pack in packs}, 'pl',
                                     'a-long-prefix-of-a-site')
        assert found == {('places', pack, 'springfield'): pack for pack in packs}
        assert client.requests == 1 and len(client.asked) > 1
        assert max(len(include) for include in client.includes) <= MAX_INCLUDE

    def test_a_pack_being_replaced(self):
        # two indexes of one pack behind the alias a moment: still one pack
        client = FakeCluster({**self.DOCS, ('streets', 'us-pa'): {}}, twins={('countries', 'us'), ('places', 'gb')})
        found = fetch_ancestor_names(client, {('countries', 'us-pa', 'united-states'), ('places', 'gb', 'london'),
                                              ('countries', None, 'united-states')}, 'pl', 'p')
        assert found == {('countries', 'us-pa', 'united-states'): 'Stany Zjednoczone',
                         ('places', 'gb', 'london'): 'Londyn',
                         ('countries', None, 'united-states'): 'Stany Zjednoczone'}

    def test_a_namesakes_name_is_not_lent(self):
        # its pack not known: asked of all, and two have the slug
        client = FakeCluster(self.DOCS)
        found = fetch_ancestor_names(client, {('places', None, 'london'), ('countries', None, 'canada')}, 'pl', 'p')
        assert found == {('countries', None, 'canada'): 'Kanada'}

    def test_a_known_pack_reads_its_own_alone(self):
        # thirty Springfields: the pack's own and its group's indexes are read, not every namesake
        docs = {('places', 'us-s{}'.format(n)): {'springfield': {'names': {'pl': 'S{}'.format(n)}}} for n in range(30)}
        client = FakeCluster(docs)
        found = fetch_ancestor_names(client, {('places', 'us-s7', 'springfield')}, 'pl', 'p')
        assert found == {('places', 'us-s7', 'springfield'): 'S7'}
        assert client.requests == 1 and len(client.asked) == 1

    def test_one_search_a_type_however_many_packs(self):
        client = FakeCluster(self.DOCS)
        fetch_ancestor_names(client, {('places', 'gb', 'london'), ('places', 'ca', 'london'),
                                      ('places', 'us-pa', 'moscow'), ('countries', 'ca', 'canada')}, 'pl', 'p')
        assert client.requests == 1
        assert sorted(index for index, _ in client.asked) == ['p-countries', 'p-places']

    def test_namesakes_crowd_nothing_out(self):
        # asked of all, each slug is counted on its own, not cut at the size
        docs = {('places', 'p{}'.format(n)): {'springfield': {'names': {'pl': 'S'}}} for n in range(30)}
        docs[('places', 'x')] = {'quahog': {'names': {'pl': 'Quahog po polsku'}}}
        client = FakeCluster(docs)
        found = fetch_ancestor_names(client, {('places', None, 'springfield'), ('places', None, 'quahog')}, 'pl', 'p')
        assert found == {('places', None, 'quahog'): 'Quahog po polsku'}


    def test_an_answer_not_whole_is_not_used_nor_remembered(self):
        # a shard of gb's failing: ca's London alone would have the slug
        client = FakeCluster(self.DOCS, broken={'gb'})
        assert fetch_ancestor_names(client, {('places', None, 'london')}, 'pl', 'p') == {}
        client.broken.clear()
        assert fetch_ancestor_names(client, {('places', 'gb', 'london')}, 'pl', 'p') == {
            ('places', 'gb', 'london'): 'Londyn'}
