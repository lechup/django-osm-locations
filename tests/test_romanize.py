"""
Names in Latin letters for the countries that write theirs in another script.

Each script by the romanization its country made official, the one on its
road signs: see utils.romanize.
"""
import pytest

from django_osm_locations.api.localize import (
    apply_language,
    fetch_ancestor_names,
    latin_name,
    localized_name,
    writes_latin,
)
from django_osm_locations.search.indexes import BASE_PROPERTIES, latin_names
from django_osm_locations.utils.romanize import LATIN, cyrillic_language, in_latin_letters, romanize


@pytest.mark.parametrize('name, latin', [
    ('Θεσσαλονίκη', 'Thessaloniki'),
    ('Ηράκλειο', 'Irakleio'),
    ('Δήμος Ηρακλείου', 'Dimos Irakleiou'),
    ('Χανιά', 'Chania'),
    ('Πειραιάς', 'Peiraias'),
    ('Κέρκυρα', 'Kerkyra'),
    ('Άγιος Νικόλαος', 'Agios Nikolaos'),
    ('Ηγουμενίτσα', 'Igoumenitsa'),
    # αυ and ευ by the sound after them
    ('Αυλώνας', 'Avlonas'),
    ('Ευκαρπία', 'Efkarpia'),
    # a diaeresis parts the pair
    ('Ταΰγετος', 'Taygetos'),
    # μπ ντ γκ: one sound at the start of a word, two inside it
    ('Μπράλος', 'Bralos'),
    ('Αμπελόκηποι', 'Ampelokipoi'),
    ('Αμύνταιο', 'Amyntaio'),
    ('Αγκίστρι', 'Agkistri'),
    ('Αγγελόκαστρο', 'Angelokastro'),
    ('Ψαχνά', 'Psachna'),
    ('Εγνατίας 24', 'Egnatias 24'),
    ('ΑΘΗΝΑ', 'ATHINA'),
])
def test_greek_by_elot_743(name, latin):
    assert romanize(name, 'GR') == latin


@pytest.mark.parametrize('name, latin', [
    ('Київ', 'Kyiv'),
    ('Харків', 'Kharkiv'),
    ('Одеса', 'Odesa'),
    ('Львів', 'Lviv'),
    ('Запоріжжя', 'Zaporizhzhia'),
    ('Чернігів', 'Chernihiv'),
    ('Вінниця', 'Vinnytsia'),
    ('Миргород', 'Myrhorod'),
    ('Згурівка', 'Zghurivka'),
    ('Юрій', 'Yurii'),
    ('Ялта', 'Yalta'),
    ('Їжакевич', 'Yizhakevych'),
    ("Знам'янка", 'Znamianka'),
    ('вулиця Хрещатик', 'vulytsia Khreshchatyk'),
])
def test_ukrainian_by_the_national_system(name, latin):
    assert romanize(name, 'UA') == latin


@pytest.mark.parametrize('country, name, latin', [
    ('BG', 'София', 'Sofia'),
    ('BG', 'Пловдив', 'Plovdiv'),
    ('BG', 'Търговище', 'Targovishte'),
    ('BG', 'Стара Загора', 'Stara Zagora'),
    ('RS', 'Београд', 'Beograd'),
    ('RS', 'Ниш', 'Niš'),
    ('RS', 'Чачак', 'Čačak'),
    ('RS', 'Ћуприја', 'Ćuprija'),
    ('RS', 'Љиг', 'Ljig'),
    ('BA', 'Бањалука', 'Banjaluka'),
    ('MK', 'Скопје', 'Skopje'),
    ('MK', 'Ѓевгелија', 'Gjevgelija'),
    ('MK', 'Кичево', 'Kichevo'),
    ('BY', 'Мінск', 'Minsk'),
    ('BY', 'Гродна', 'Hrodna'),
    ('BY', 'Брэст', 'Brest'),
    ('BY', 'Віцебск', 'Viciebsk'),
    ('BY', 'Магілёў', 'Mahilioŭ'),
    ('BY', 'Гомель', 'Homieĺ'),
    ('BY', 'Маладзечна', 'Maladziečna'),
    ('BY', 'Глыбокае', 'Hlybokaje'),
    ('MD', 'Тирасполь', 'Tiraspol'),
    ('MD', 'Рыбница', 'Rybnitsa'),
])
def test_cyrillic_by_the_language_of_the_country(country, name, latin):
    assert romanize(name, country) == latin


@pytest.mark.parametrize('name, language', [
    ('Магілёў', 'be'),
    ('Ѓевгелија', 'mk'),
    ('Ћуприја', 'sr'),
    ('Київ', 'uk'),
    ('Тирасполь', 'ru'),
])
def test_cyrillic_with_no_country_by_the_letters_only_one_language_has(name, language):
    assert cyrillic_language(name) == language


@pytest.mark.parametrize('name, latin', [
    ('თბილისი', 'Tbilisi'),
    ('ქუთაისი', 'Kutaisi'),
    ('ბათუმი', 'Batumi'),
    ('მცხეთა', 'Mtskheta'),
    ('ფოთი', 'Poti'),
    ('ზუგდიდი', 'Zugdidi'),
    ('ახალი ათონი', 'Akhali Atoni'),
])
def test_georgian_by_the_national_system_without_apostrophes(name, latin):
    assert romanize(name, 'GE') == latin


@pytest.mark.parametrize('name, latin', [
    ('Երևան', 'Yerevan'),
    ('Գյումրի', 'Gyumri'),
    ('Վանաձոր', 'Vanadzor'),
    ('Էջմիածին', 'Ejmiatsin'),
    ('Ոսկեպար', 'Voskepar'),
    ('Աբովյան', 'Abovyan'),
])
def test_armenian_by_bgn_pcgn(name, latin):
    assert romanize(name, 'AM') == latin


@pytest.mark.parametrize('name', ['Kraków', 'Straße des 17. Juni', '', None, '12'])
def test_a_name_in_latin_letters_needs_nothing(name):
    assert romanize(name, 'PL') is None


@pytest.mark.parametrize('country, name, latin', [
    ('BA', 'Bosna i Hercegovina / Босна и Херцеговина', 'Bosna i Hercegovina'),
    ('BA', 'Република Српска / Republika Srpska', 'Republika Srpska'),
    ('BA', 'Istočno Sarajevo / Источно Сарајево', 'Istočno Sarajevo'),
    ('BA', 'BANJA LUKA / Бања Лука', 'BANJA LUKA'),
    # halves that are not the same name stay two
    ('BA', 'Sarajevo / Брчко', 'Sarajevo / Brčko'),
    ('UA', 'Київ / Kiev', 'Kyiv / Kiev'),
])
def test_a_name_in_both_scripts_is_one_name(country, name, latin):
    assert romanize(name, country) == latin


def test_a_slash_in_a_word_is_no_second_script():
    assert romanize('Улица 1/2', 'RS') == 'Ulica 1/2'


def test_only_the_other_script_is_romanized():
    assert romanize('Λεωφόρος Βασιλίσσης Σοφίας (Vasilissis Sofias) 7', 'GR') == \
        'Leoforos Vasilissis Sofias (Vasilissis Sofias) 7'


class TestTheDocument:
    """What the index is given: the name romanized, to be found and shown so."""

    def _doc(self, **fields):
        return dict({
            'name': 'Εγνατία', 'names': {'en': 'Egnatia Odos'}, 'names_all': ['Egnatia Odos'],
            'ancestry_names': ['Ελλάς', 'Δήμος Θεσσαλονίκης', 'Θεσσαλονίκη', 'Ελλάς'],
        }, **fields)

    def test_its_own_name_among_its_names_and_found_with_them(self):
        doc = latin_names(self._doc(), 'GR')
        assert doc['names'] == {'en': 'Egnatia Odos', LATIN: 'Egnatia'}
        assert doc['names_all'] == ['Egnatia', 'Egnatia Odos']

    def test_its_ancestors_in_a_field_of_their_own(self):
        doc = latin_names(self._doc(), 'GR')
        assert doc['ancestry_latin'] == ['Ellas', 'Dimos Thessalonikis', 'Thessaloniki']
        # what the path is shown from stays as it was
        assert doc['ancestry_names'] == ['Ελλάς', 'Δήμος Θεσσαλονίκης', 'Θεσσαλονίκη', 'Ελλάς']

    def test_a_latin_name_a_mapper_gave_stands(self):
        doc = latin_names(self._doc(names={'el-Latn': 'Egnatía'}, names_all=['Egnatía']), 'GR')
        assert doc['names'] == {'el-Latn': 'Egnatía'}

    def test_a_name_in_latin_letters_has_nothing_added(self):
        doc = {'name': 'Kraków', 'names': None, 'names_all': None, 'ancestry_names': ['Polska']}
        assert latin_names(dict(doc), 'PL') == dict(doc, ancestry_latin=None)

    def test_the_ancestors_are_searched_as_ancestry_names_are(self):
        assert BASE_PROPERTIES['ancestry_latin'] == BASE_PROPERTIES['ancestry_names']


class TestShown:
    """``lang=`` a language written in Latin letters: the romanized name where there is no translation."""

    GREEK = {'type': 'places', 'name': 'Καλαμάκι', 'names': {LATIN: 'Kalamaki', 'fr': 'Calamaki'}}

    def test_a_translation_wins(self):
        assert localized_name(self.GREEK, 'fr') == 'Calamaki'

    def test_with_none_the_name_romanized(self):
        assert localized_name(self.GREEK, 'pl') == 'Kalamaki'
        assert localized_name(self.GREEK, 'en-GB') == 'Kalamaki'

    def test_a_language_of_another_script_has_it_as_written(self):
        assert localized_name(self.GREEK, 'ru') == 'Καλαμάκι'
        assert localized_name(self.GREEK, 'el') == 'Καλαμάκι'

    def test_a_latin_name_a_mapper_gave(self):
        assert latin_name({'sr-Latn': 'Beograd', 'en': 'Belgrade'}) == 'Beograd'
        assert latin_name({'sr-Latn': 'Beograd'}, own='Београд') == 'Beograd'

    @pytest.mark.parametrize('own,names,latin', [
        ('ירושלים', {'he-Latn': 'Yerushalayim'}, 'Yerushalayim'),
        ('東京', {'ja-Latn': 'Tōkyō'}, 'Tōkyō'),
        ('Београд', {'sr-Latn': 'Beograd'}, 'Beograd'),
    ])
    def test_another_script_than_those_romanized(self, own, names, latin):
        """romanize leaves Hebrew and Japanese alone, and they are still not Latin letters."""
        assert latin_name(names, own=own) == latin

    def test_none_where_its_own_is_in_latin_letters(self):
        """A Japanese romanization of a Latin name is not its name in English."""
        region = {'type': 'country-subareas', 'name': 'Höfuðborgarsvæðið',
                  'names': {'ja-Latn': 'Hofudoborugasuveidi', 'de': 'Hauptstadtregion'}}
        assert latin_name(region['names'], own=region['name']) is None
        assert localized_name(region, 'en') == 'Höfuðborgarsvæðið'
        assert localized_name(region, 'de') == 'Hauptstadtregion'

    @pytest.mark.parametrize('language, latin', [
        ('pl', True), ('en-GB', True), ('sr-Latn', True), ('tr', True),
        ('sr', False), ('uk', False), ('el', False), ('ka', False), ('zh-Hant', False),
    ])
    def test_which_languages_are_written_in_latin_letters(self, language, latin):
        assert writes_latin(language) is latin

    def test_an_address_is_its_street_and_number_in_latin_letters(self):
        hit = {'type': 'addresses', 'name': 'Εγνατίας 24',
               'names': {'en': 'Hotel Egnatia', LATIN: 'Egnatias 24'}}
        apply_language([hit], 'en', {})
        assert hit['name'] == 'Egnatias 24'

    def test_an_address_in_latin_letters_keeps_its_name(self):
        hit = {'type': 'addresses', 'name': 'Marszałkowska 81', 'names': {'pl': 'Żabka'}}
        apply_language([hit], 'en', {})
        assert hit['name'] == 'Marszałkowska 81'

    def test_an_ancestor_romanized(self):
        from django.core.cache import cache

        cache.clear()

        class Search:
            def search(self, index, body, ignore_unavailable):
                return {'hits': {'hits': [{'_source': {
                    'slug': 'thessaloniki', 'names': {LATIN: 'Thessaloniki'}, 'ancestry_slugs': ['ellada'],
                    'ancestry': [{'level': 'country', 'slug': 'ellada'}]}}]}}

        try:
            found = fetch_ancestor_names(Search(), {('places', 'ellada', 'thessaloniki', ('ellada',))}, 'de', 'p')
        finally:
            cache.clear()
        assert found == {('places', 'ellada', 'thessaloniki', ('ellada',)): 'Thessaloniki'}

    def test_an_ancestor_in_latin_letters_keeps_its_name(self):
        from django.core.cache import cache

        cache.clear()

        class Search:
            def search(self, index, body, ignore_unavailable):
                return {'hits': {'hits': [{'_source': {
                    'slug': 'hofudborgarsvaedid', 'name': 'Höfuðborgarsvæðið',
                    'names': {'ja-Latn': 'Hofudoborugasuveidi'}, 'ancestry_slugs': ['island'],
                    'ancestry': [{'level': 'country', 'slug': 'island'}]}}]}}

        try:
            found = fetch_ancestor_names(Search(), {('country-subareas', 'island', 'hofudborgarsvaedid', ('island',))}, 'en', 'p')
        finally:
            cache.clear()
        assert found == {}


@pytest.mark.parametrize('text,latin', [
    ('Höfuðborgarsvæðið', True), ('Łódź', True), ("Coeur d'Alene 12", True), ('', True),
    ('Hawaiʻi', True), ('Rua 1º de Maio', True), ('Ẓ', True),
    ('Београд', False), ('ירושלים', False), ('東京', False), ('Ελλάδα', False), ('Kraków / Краків', False),
])
def test_in_latin_letters(text, latin):
    assert in_latin_letters(text) is latin
