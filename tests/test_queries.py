"""
Request parameters to OpenSearch queries.

No server needed: these assert the query body, which is where the API's
behaviour actually lives.
"""
import re

import pytest

from django_osm_locations.api.queries import (
    WHOLE_WORD_FIELDS,
    QueryError,
    apply_scoring,
    build_body,
    build_query,
    build_sort,
    exclude_types,
    folded_forms,
    parse_bbox,
    parse_near,
    parse_page,
    parse_types,
    parse_within,
    postcode_forms,
    read_query,
    within_the_prefixes,
    whole_number_clause,
    whole_numbers,
    word_runs,
)


class TestTypes:
    def test_defaults_to_every_type(self):
        assert set(parse_types(None)) == {
            'countries', 'country-subareas', 'places', 'place-subareas', 'streets',
            'addresses',
        }

    def test_parses_a_subset(self):
        assert parse_types('places,streets') == ['places', 'streets']

    def test_rejects_unknown_types(self):
        with pytest.raises(QueryError) as exc:
            parse_types('places,villages')
        assert 'villages' in str(exc.value)


class TestExcludedTypes:
    def test_everything_but_addresses(self):
        assert exclude_types(parse_types(None), 'addresses') == [
            name for name in parse_types(None) if name != 'addresses']

    def test_several(self):
        assert exclude_types(parse_types(None), 'addresses, streets') == [
            name for name in parse_types(None) if name not in ('addresses', 'streets')]

    def test_from_the_types_asked_for(self):
        assert exclude_types(parse_types('streets,addresses'), 'addresses') == ['streets']

    def test_a_type_not_searched_changes_nothing(self):
        """/api/streets/?exclude_type=addresses is still the streets."""
        assert exclude_types(['streets'], 'addresses') == ['streets']

    @pytest.mark.parametrize('value', [None, ''])
    def test_absent_changes_nothing(self, value):
        assert exclude_types(['streets', 'addresses'], value) == ['streets', 'addresses']

    def test_rejects_unknown_types(self):
        with pytest.raises(QueryError) as exc:
            exclude_types(parse_types(None), 'villages')
        assert 'villages' in str(exc.value)

    def test_rejects_leaving_nothing(self):
        with pytest.raises(QueryError):
            exclude_types(['streets'], 'streets')


class TestWhatIsTyped:
    """What people in Poland type around an address, and no name carries."""

    @pytest.mark.parametrize('q,required', [
        ('ul. Floriańska 14, Kraków', 'Floriańska 14, Kraków'),
        ('ul.Floriańska 14', 'Floriańska 14'),
        ('UL. Floriańska 14', 'Floriańska 14'),
        ('ul Floriańska 14', 'Floriańska 14'),
        ('ulica Floriańska', 'Floriańska'),
        ('Kraków, ul. Floriańska 14', 'Kraków, Floriańska 14'),
    ])
    def test_ul_is_dropped(self, q, required):
        assert read_query(q).required == required

    @pytest.mark.parametrize('q', ['Ulmowa 3', 'Ułańska 2', 'Pulawska 1', 'Kraków, Ulanów'])
    def test_only_as_a_word_of_its_own(self, q):
        assert read_query(q).required == q


class TestApostrophes:
    """
    An apostrophe between letters is inside the word, as the index's
    tokenizer keeps it. Split, "Coeur d'Alene" was required as "Coeur d
    'Alene": the city's d'alene had no alene, and only the addresses whose
    addr:city reads "Coeur d' Alene" had every word.
    """

    @pytest.mark.parametrize('q', ["Coeur d'Alene", "coeur d'alene", 'O’Fallon', "Lee's Summit",
                                   "Sant'Angelo dei Lombardi", 'Знам’янка', "Via dell'Arcadia 7, Roma"])
    def test_required_as_typed(self, q):
        assert read_query(q).required == q

    def test_one_word_to_misspell(self):
        from django_osm_locations.api.queries import fuzzy_words

        assert fuzzy_words("Coeur d'Alene") == ['Coeur', "d'Alene"]
        assert fuzzy_words('O’Fallon') == ['O’Fallon']

    def test_required_in_the_query(self):
        strict = build_query(q="Coeur d'Alene")['bool']['must'][0]['multi_match']
        assert strict['query'] == "Coeur d'Alene"

    @pytest.mark.parametrize('q', ["L'Aquila", "d'Alene"])
    def test_at_the_start_too(self, q):
        assert read_query(q).required == q


class TestTheWordForAStreetByLanguage:
    """
    "ulica" is skipped in the languages that write it before a name; Croatian
    names may carry it, so a whole name is tried with it and without.
    """

    @pytest.mark.parametrize('languages,required', [
        (None, 'Stjepana Radića 16, Zadar'),
        (('hr',), 'Stjepana Radića 16, Zadar'),
        (('pl',), 'Stjepana Radića 16, Zadar'),
        (('en', 'sl'), 'Stjepana Radića 16, Zadar'),
        (('en',), 'Ulica Stjepana Radića 16, Zadar'),
        ((), 'Ulica Stjepana Radića 16, Zadar'),
    ])
    def test_skipped_in_the_languages_that_write_it(self, languages, required):
        assert read_query('Ulica Stjepana Radića 16, Zadar', languages).required == required

    @pytest.mark.parametrize('q', ['ul. Floriańska 14', 'ul.Floriańska 14', 'ul Floriańska 14'])
    def test_written_short_in_any_language(self, q):
        assert read_query(q, ('en',)).required == 'Floriańska 14'

    def test_a_whole_name_is_tried_with_it_and_without(self):
        from django_osm_locations.api.queries import exact_name_functions

        tried = {list(clause['match'].values())[0] for clause in
                 exact_name_functions('Ulica Stjepana Radića 16, Zadar')[0]['filter']['bool']['should']}
        # Zadar's house is named with it, Sukošan's without
        assert {'Ulica Stjepana Radića 16', 'Stjepana Radića 16'} <= tried

    def test_the_whole_query_without_it_is_left_to_the_name(self):
        """name.exact is matched against the query read, which has lost the word."""
        from django_osm_locations.api.queries import exact_name_functions

        tried = {list(clause['match'].values())[0] for clause in
                 exact_name_functions('Ulica Stjepana Radića 16')[0]['filter']['bool']['should']}
        assert 'Ulica Stjepana Radića 16' in tried
        assert 'Stjepana Radića 16' not in tried

    def test_not_skipped_it_is_tried_as_typed(self):
        from django_osm_locations.api.queries import exact_name_functions

        tried = {list(clause['match'].values())[0] for clause in
                 exact_name_functions('Ulica Stjepana Radića 16, Zadar', ('en',))[0]['filter']['bool']['should']}
        assert 'Ulica Stjepana Radića 16' in tried

    @pytest.mark.parametrize('lang,header,languages', [
        ('hr', 'en-GB,en;q=0.9', ('hr',)),
        ('pt-BR', None, ('pt',)),
        ('zh_Hant', None, ('zh',)),
        (None, 'hr-HR,hr;q=0.9,en-US;q=0.8,en;q=0.7', ('hr', 'en')),
        ('', 'pl', ('pl',)),
        (None, 'de;q=0, sl ; q=0.5, *;q=0.1', ('sl',)),
        (None, 'en;q=abc,hr', ('hr',)),
        (None, '*', None),
        (None, '', None),
        (None, None, None),
    ])
    def test_the_languages_asked_in(self, lang, header, languages):
        from django_osm_locations.api.street_words import asked_languages

        assert asked_languages(lang, header) == languages

    @pytest.mark.parametrize('q,relaxed,scored', [
        ('al. 3 Maja 5', '3 Maja 5', 'aleja 3 Maja 5'),
        ('Al. Jerozolimskie 65', 'Jerozolimskie 65', 'aleja Jerozolimskie 65'),
        ('os. Tysiąclecia 12', 'Tysiąclecia 12', 'osiedle Tysiąclecia 12'),
        ('pl. Defilad 1', 'Defilad 1', 'plac Defilad 1'),
    ])
    def test_al_os_pl_are_required_until_nothing_has_them(self, q, relaxed, scored):
        """As typed they are the start of the word, so Aleja and Aleje are both found."""
        reading = read_query(q)
        assert (reading.required, reading.relaxed, reading.scored) == (q, relaxed, scored)

    def test_a_postcode_is_not_a_word(self):
        reading = read_query('Floriańska 14, 31-019 Kraków')
        assert reading.postcodes == ['31-019']
        assert reading.required == 'Floriańska 14, Kraków'
        assert reading.numbers == ['14']

    @pytest.mark.parametrize('q', ['Marszałkowska 29-30', 'Wiejska 4/6/8', '00700 Roma'])
    def test_nor_is_anything_else_a_postcode(self, q):
        assert read_query(q).postcodes == []

    @pytest.mark.parametrize('q,postcodes,required,numbers', [
        ('Sierichstraße 183, 22299 Hamburg', ['22299'], 'Sierichstraße 183, Hamburg', ['183']),
        ('22299 Hamburg, Sierichstraße 183', ['22299'], 'Hamburg, Sierichstraße 183', ['183']),
        ('Via Roma 5, 00184 Roma', ['00184'], 'Via Roma 5, Roma', ['5']),
        # every number has five digits: the last, as an American address ends
        ('12345 Main Street, Springfield 62701', ['62701'], '12345 Main Street, Springfield',
         ['12345']),
    ])
    def test_five_digits_beside_a_house_number_are_a_postcode(self, q, postcodes, required, numbers):
        """Read as a second house number, nothing had every word."""
        reading = read_query(q)
        assert (reading.postcodes, reading.required, reading.numbers) == (postcodes, required, numbers)

    @pytest.mark.parametrize('q', ['12345 Main Street', '22299 Hamburg', 'Hauptstraße 12345'])
    def test_alone_five_digits_are_a_house_number(self, q):
        reading = read_query(q)
        assert reading.postcodes == [] and reading.required == q

    @pytest.mark.parametrize('q,required,numbers', [
        ('Ålekistevej 95, 2. th., Københavns Kommune', 'Ålekistevej 95, Københavns Kommune', ['95']),
        ('Ålekistevej 95 st. tv., København', 'Ålekistevej 95, København', ['95']),
        ('Nørrebrogade 12, 3. sal, København', 'Nørrebrogade 12, København', ['12']),
        ('Storgatan 5 lgh 1101, Stockholm', 'Storgatan 5, Stockholm', ['5']),
        ('Mannerheimintie 5 A 12, Helsinki', 'Mannerheimintie 5, Helsinki', ['5']),
        ('Mannerheimintie 5 B 2', 'Mannerheimintie 5', ['5']),
        # the floor between the house and the postcode
        ('Vesterbrogade 12, 2. th., 1620 København V', 'Vesterbrogade 12, København V', ['12']),
        ('Mannerheimintie 5 A 12, 00100 Helsinki', 'Mannerheimintie 5, Helsinki', ['5']),
    ])
    def test_other_countries_flats_are_dropped(self, q, required, numbers):
        """No address goes down to the flat, and no name has its words."""
        reading = read_query(q)
        assert (reading.required, reading.numbers) == (required, numbers)

    @pytest.mark.parametrize('q', [
        '5th Avenue 12, New York', 'Kerkstraat 12 A, Utrecht', 'Østergade 2, Odense',
        # no house before them: a street being typed, a travessa, a street's St.
        'Douglas, St. Th', 'Hvidovre, 2. Tv', 'Main St. TV Centre 3, Leeds',
    ])
    def test_nor_is_anything_else_a_flat(self, q):
        assert read_query(q).required == q

    def test_nor_a_travessa(self):
        """Its "Tv." is a street word, required as no word and scored written out."""
        reading = read_query('1. Tv. do Carmo 5, Lisboa')
        assert (reading.scored, reading.numbers) == ('1. travessa do Carmo 5, Lisboa', ['1', '5'])

    @pytest.mark.parametrize('q,languages,required', [
        ('Mannerheimintie 5 A 12, Helsinki', ('fi',), 'Mannerheimintie 5, Helsinki'),
        ('Mannerheimvägen 5 A 12, Helsingfors', ('sv', 'en'), 'Mannerheimvägen 5, Helsingfors'),
        ('Storgata 12 B 3, Oslo', ('nb',), 'Storgata 12 B 3, Oslo'),
        ('350 S 400, Salt Lake City', ('en',), '350 S 400, Salt Lake City'),
    ])
    def test_a_stairway_only_in_finlands_languages(self, q, languages, required):
        assert read_query(q, languages).required == required

    @pytest.mark.parametrize('q,postcodes,required,numbers', [
        # four digits or three after the house, before the town
        ('Im Garsill 3, 9494 Schaan', ['9494'], 'Im Garsill 3, Schaan', ['3']),
        ('Rue Pierre Thinnes 20, 2614 Luxembourg', ['2614'], 'Rue Pierre Thinnes 20, Luxembourg', ['20']),
        ('Víðimelur 51, 107 Reykjavíkurborg', ['107'], 'Víðimelur 51, Reykjavíkurborg', ['51']),
        ('Vesterbrogade 12, 1620 København V', ['1620'], 'Vesterbrogade 12, København V', ['12']),
        # with the country's letters
        ('20 Rue Pierre Thinnes, L-2614 Luxembourg', ['L-2614'], '20 Rue Pierre Thinnes, Luxembourg', ['20']),
        # Britain's, the Isle of Man's, Ireland's, the Netherlands', Sweden's
        ('5 Victoria Avenue, Douglas IM2 4AP', ['IM2 4AP'], '5 Victoria Avenue, Douglas', ['5']),
        ('10 Downing Street, London SW1A 2ND', ['SW1A 2ND'], '10 Downing Street, London', ['10']),
        ('Main Street, Ballymote F56 KCDE', ['F56 KCDE'], 'Main Street, Ballymote', []),
        ('Downing Street, SW1A 2AA', ['SW1A 2AA'], 'Downing Street', []),
        ('57 John Street, Waterford X91 F974', ['X91 F974'], '57 John Street, Waterford', ['57']),
        ('Damrak 1, 1012 LG Amsterdam', ['1012 LG'], 'Damrak 1, Amsterdam', ['1']),
        ('Damrak 1, 1012lg Amsterdam', ['1012lg'], 'Damrak 1, Amsterdam', ['1']),
        ('Drottninggatan 5, 111 51 Stockholm', ['111 51'], 'Drottninggatan 5, Stockholm', ['5']),
        # without a comma only with its letters, right after the house
        ('Rue Pierre Thinnes 20 L-2614 Luxembourg', ['L-2614'], 'Rue Pierre Thinnes 20 Luxembourg', ['20']),
        # the country's letters go with it
        ('Damrak 1, NL-1012 LG Amsterdam', ['1012 LG'], 'Damrak 1, Amsterdam', ['1']),
        ('Floriańska 14, PL-31-019 Kraków', ['31-019'], 'Floriańska 14, Kraków', ['14']),
        ('Im Garsill 3, FL-9494 Schaan', ['FL-9494'], 'Im Garsill 3, Schaan', ['3']),
    ])
    def test_other_countries_postcodes_are_not_words(self, q, postcodes, required, numbers):
        """Read as words, none was a word any name had, and nothing had every word."""
        reading = read_query(q)
        assert (reading.postcodes, reading.required, reading.numbers) == (postcodes, required, numbers)

    @pytest.mark.parametrize('q', [
        '1600 Pennsylvania Avenue, Washington',   # the house first
        'Rue du 8 Mai 1945 12, Paris',           # a year after a word
        '3 Maja 123, Kraków',                    # a house after a word
        'Storgatan 5 lgh 1101, Stockholm',       # a flat
        'Springfield, 123 Main Street',          # the town, then the house
        'A-7052 Málaga',                         # a road, beside no house
        'A12 Main 5',                            # a road, and a word
        'Laugavegur 1, Reykjavík',
        'Blanchardstown Corporate Park 2 221 Blanchardstown',  # the street's number, then the house
        'Via 25 Aprile, 123 Milano',             # a street named with a number, then the house
        'Flat 3, 221 Baker Street, London',      # a flat, then the house
        'Suite 200, 1234 Main Street',           # a suite, then the house of a street
        'Carretera N-340, 245, Estepona',        # a road, then the house
        'Apt 4, 123 Main St',                    # a flat, then the house
        'Suite 900, 1355 Market St',
        'Suite 5, 1234 NE Main St',
        'Flat 3, 221 Baker St',
        'Unit A1 2nd Floor, 10 High Street',     # an ordinal, not a postcode's end
        'W42nd St, New York',
        '57 N11 MAIN ST, ARKLOW',                # a road and a street in capitals
    ])
    def test_nor_are_these_postcodes(self, q):
        assert read_query(q).postcodes == []

    @pytest.mark.parametrize('q,postcodes,kept,numbers', [
        # the house is 350, not a postcode because there is another number
        ('Empire State Building, 350 Fifth Avenue, New York, NY 10118', ['10118'], 'Fifth Avenue', ['350']),
        ('Hôtel du Louvre, 120 Rue de Rivoli, 75001 Paris', ['75001'], 'Rue de Rivoli', ['120']),
        # an American house and its quarter of the town, not a Dutch postcode
        ('1234 SW 8th St, Miami, FL 33135', ['33135'], 'SW 8th', ['1234', '8th']),
        ('1234 NE Main St, Portland, OR 97232', ['97232'], 'NE Main', ['1234']),
        # a road with its letters, not a postcode with its country's
        ('Carretera A-7052, 29010 Málaga', ['29010'], 'A-7052', ['7052']),
    ])
    def test_the_house_where_another_number_is_the_postcode(self, q, postcodes, kept, numbers):
        reading = read_query(q)
        assert (reading.postcodes, reading.numbers) == (postcodes, numbers)
        assert kept in reading.scored

    def test_a_postcode_scores_in_the_forms_an_address_carries_it(self):
        """Luxembourg's addresses have 2614 where L-2614 is typed; Britain's IM2 4AP for im24ap."""
        forms = postcode_forms(['L-2614', 'im24ap', 'x91f974', '1012lg', '111 51'])
        assert {'2614', 'L-2614', 'IM2 4AP', 'X91 F974', '1012 LG', '1012LG', '11151', '111 51'} <= set(forms)

    def test_the_scoring_asks_for_every_form(self):
        query = apply_scoring({'match_all': {}}, q='Rue Pierre Thinnes 20, L-2614 Luxembourg')
        terms = [clause['terms'][field] for f in query['function_score']['functions']
                 for clause in f.get('filter', {}).get('bool', {}).get('should', [])
                 for field in ('postcode', 'postcodes') if field in clause.get('terms', {})]
        # the house's own, and its street's, town's and district's
        assert len(terms) == 2 and all({'2614', 'L-2614'} <= set(forms) for forms in terms)

    @pytest.mark.parametrize('q', ['Floriańska 14 m. 3', 'Floriańska 14 m 3', 'Floriańska 14 M.3',
                                   'Floriańska 14 lok. 3', 'Floriańska 14 lokal 3'])
    def test_a_flat_after_the_house_is_dropped(self, q):
        reading = read_query(q)
        assert (reading.required, reading.scored, reading.numbers) == (
            'Floriańska 14', 'Floriańska 14', ['14'])

    @pytest.mark.parametrize('q', ['Lipowa 3 Maja 5', 'Dolne 1 Maja 2', 'Lipowa 3 Mielec'])
    def test_a_word_after_a_number_is_no_flat(self, q):
        assert read_query(q).required == q

    @pytest.mark.parametrize('q,relaxed', [
        ('Osiedle Urocze 1 Kraków', 'Urocze 1 Kraków'),
        ('Aleja 3 Maja 5', '3 Maja 5'),
        ('Kraków, Plac Nowy', 'Kraków, Nowy'),
    ])
    def test_and_so_are_osiedle_aleja_plac_typed_whole(self, q, relaxed):
        """A name leaves them out as often as it carries them, however they are typed."""
        reading = read_query(q)
        assert (reading.required, reading.relaxed, reading.scored) == (q, relaxed, q)

    @pytest.mark.parametrize('q', ['Osiedle', 'Plac', 'aleja', 'os. 5', 'Floriańska 14', 'Abbey Rd'])
    def test_nothing_to_relax(self, q):
        """Alone, or with only a number, the word is the query; other words are not left out."""
        assert read_query(q).relaxed is None

    def test_relaxed_the_words_a_name_leaves_out_are_not_required(self):
        strict = build_query(q='Osiedle Urocze 1')['bool']['must'][0]['multi_match']
        relaxed = build_query(q='Osiedle Urocze 1', relaxed=True)['bool']
        assert strict['query'] == 'Osiedle Urocze 1'
        assert relaxed['must'][0]['multi_match']['query'] == 'Urocze 1'
        # and it still scores
        assert relaxed['should'][0]['multi_match']['query'] == 'Osiedle Urocze 1'

    @pytest.mark.parametrize('q,required', [
        ('Floriańska 14/3, Kraków', 'Floriańska 14, Kraków'),
        ('Floriańska 12a/3', 'Floriańska 12a'),
        ('Lipowa 1 Maja 31/33', 'Lipowa 1 Maja 31'),
        ('3/5 Maja', '3 Maja'),
    ])
    def test_after_a_slash_it_scores_and_is_not_required(self, q, required):
        """14/3 is as often house 14, flat 3, as a house numbered 14/3."""
        reading = read_query(q)
        assert reading.required == required
        assert reading.scored == q

    @pytest.mark.parametrize('q', ['Via Girolamo Cocconi 15/a, Roma', 'Sobolowa 2/LU4, Łódź',
                                   'Via Roma 15/A'])
    def test_a_letter_after_the_slash_is_the_house_not_a_flat(self, q):
        """In Italy 15/a is a house of its own, beside 15."""
        assert read_query(q).required == q

    def test_the_number_is_kept_whole(self):
        assert read_query('Floriańska 14/3').numbers == ['14/3']

    @pytest.mark.parametrize('q', ['ul.', '31-019', 'ul. 31-019'])
    def test_nothing_left_is_the_query_as_typed(self, q):
        assert read_query(q).required == q

    def test_everything_at_once(self):
        reading = read_query('ul. Floriańska 14/3 m. 2, 31-019 Kraków')
        assert reading.required == 'Floriańska 14, Kraków'
        assert reading.postcodes == ['31-019']


class TestStreetWordsOfOtherLanguages:
    """Str., Rd, Ave, bd, v.le: written out for scoring, never required."""

    @pytest.mark.parametrize('q,required,scored', [
        # the start of its word: found as a prefix, so it stays required
        ('Berliner Str. 5', 'Berliner Str. 5', 'Berliner straße 5'),
        ('Berliner Str 5 Potsdam', 'Berliner Str 5 Potsdam', 'Berliner straße 5 Potsdam'),
        ('Fifth Ave', 'Fifth Ave', 'Fifth avenue'),
        # not the start of its word: "rd" finds no Road
        ('Abbey Rd', 'Abbey', 'Abbey road'),
        ('Sunset Blvd.', 'Sunset', 'Sunset boulevard'),
        ('bd Haussmann', 'Haussmann', 'boulevard Haussmann'),
        ('V.le Europa 3', 'Europa 3', 'viale Europa 3'),
        ('P.zza Navona', 'Navona', 'piazza Navona'),
        ('Avda. de América', 'de América', 'avenida de América'),
    ])
    def test_written_out(self, q, required, scored):
        reading = read_query(q)
        assert (reading.required, reading.scored) == (required, scored)

    @pytest.mark.parametrize('q,scored', [
        ('Hauptstr. 5', 'Hauptstraße 5'),
        ('Hauptstr 5 Bonn', 'Hauptstraße 5 Bonn'),
        ('Bahnhofstr.', 'Bahnhofstraße'),
    ])
    def test_glued_to_the_name_it_is_written_out_and_still_required(self, q, scored):
        reading = read_query(q)
        assert reading.scored == scored
        assert reading.required == q

    def test_an_abbreviation_of_several_words_is_tried_as_each(self):
        """The query does not say its country: pl. is plac, Platz and Place."""
        reading = read_query('Pariser Pl. 1')
        assert reading.variants == ('Pariser plac 1', 'Pariser platz 1', 'Pariser place 1')
        assert reading.also == ('platz', 'place')
        assert (reading.required, reading.relaxed) == ('Pariser Pl. 1', 'Pariser 1')

    def test_each_reading_is_tried_as_a_whole_name(self):
        from django_osm_locations.api.queries import exact_name_functions

        tried = [list(clause['match'].values())[0]
                 for clause in exact_name_functions('Pariser Pl. Berlin')[0]['filter']['bool']['should']]
        assert 'Pariser platz' in tried and 'Pariser plac' in tried

    def test_without_a_dot_it_may_be_a_name_being_typed(self):
        """"Kraków Rd" is on its way to Rdzawa as likely as it is a road."""
        reading = read_query('Kraków Rd')
        assert reading.required == 'Kraków'
        assert reading.also == ('Rd',)
        scored = build_query(q='Kraków Rd')['bool']['should'][0]['multi_match']['query']
        assert scored == 'Kraków road Rd'

    @pytest.mark.parametrize('q', ['Rd', 'Al', 'Os', 'Tr', 'Alabama', 'Trakt 5', 'Ostrów al'])
    def test_what_is_not_an_abbreviation(self, q):
        """Alone, or without the dot the language writes: the start of a name."""
        reading = read_query(q)
        assert (reading.required, reading.scored) == (q, q)

    def test_st_is_left_as_typed(self):
        """Street, saint, sankt and sint: and already the start of three of them."""
        reading = read_query('St. Pauli 3')
        assert (reading.required, reading.scored) == ('St. Pauli 3', 'St. Pauli 3')


class TestTypos:
    def test_every_word_as_typed_or_misspelt(self):
        from django_osm_locations.api.queries import FUZZY_BOOST

        either = build_query(q='Marszałkowska Warszwa', fuzzy=True)['bool']['must'][0]['bool']
        as_typed, misspelt = either['should']
        assert either['minimum_should_match'] == 1
        assert as_typed == build_query(q='Marszałkowska Warszwa')
        assert misspelt['bool']['boost'] == FUZZY_BOOST
        words = [clause['bool']['should'][1]['multi_match'] for clause in misspelt['bool']['must']]
        assert [w['query'] for w in words] == ['Marszałkowska', 'Warszwa']
        assert all(w['fuzziness'] == 'AUTO' and w['prefix_length'] == 1 for w in words)

    def test_a_word_may_also_be_the_start_of_one(self):
        """The last word is often still being typed: "Warszwa Marsz"."""
        misspelt = build_query(q='Warszwa Marsz', fuzzy=True)['bool']['must'][0]['bool']['should'][1]
        prefix = misspelt['bool']['must'][1]['bool']['should'][0]['multi_match']
        assert prefix['query'] == 'Marsz' and 'fuzziness' not in prefix

    def test_no_address_is_found_misspelt(self):
        misspelt = build_query(q='Warszwa', fuzzy=True)['bool']['must'][0]['bool']['should'][1]
        assert misspelt['bool']['must_not'] == [{'term': {'type': 'addresses'}}]

    def test_a_house_number_is_not_a_word_to_misspell(self):
        from django_osm_locations.api.queries import fuzzy_words

        assert fuzzy_words('ul. Marszałkowska 10, Warszwa') == ['Marszałkowska', 'Warszwa']
        assert fuzzy_words('12') == []

    @pytest.mark.parametrize('q,name,ancestry,found', [
        ('Marszałkowska Warszawa', 'Marszałkowska', ['Polska', 'Warszawa'], True),
        ('marszalkowska warszawa', 'Marszałkowska', ['Polska', 'Warszawa'], True),
        ('Marszałkowska Warsz', 'Marszałkowska', ['Polska', 'Warszawa'], True),
        ('Marszałkowska 10 Warszawa', 'Marszałkowska', ['Polska', 'Warszawa'], True),
        ('Szczecno', 'Szczecno', ['Polska'], True),
        # one word, and only the start of the name: how a typo finds a village
        ('Szczecn', 'Szczecno', ['Polska'], False),
        ('Hambrug', 'Hambrüggeweg', ['Deutschland', 'Metelen'], False),
        ('Marszałk Warszawa', 'Marszałkowska', ['Polska', 'Warszawa'], False),
        # an apostrophe inside the last word: d'alene is d and the start of alene
        ("Coeur d'Alene", "Coeur d'Alene", ['United States', 'Idaho'], True),
        ("Coeur d'Al", "Coeur d'Alene", ['United States', 'Idaho'], True),
        ("Sherman Avenue Coeur d'Alene", 'Sherman Avenue', ['Idaho', "Coeur d'Alene"], True),
        ("Coeur d'Alenr", "Coeur d'Alene", ['United States', 'Idaho'], False),
        ("Coeur x'Alene", "Coeur d'Alene", ['United States', 'Idaho'], False),
        ('O’Fallon', "O'Fallon", ['United States', 'Missouri'], True),
    ])
    def test_found_as_typed(self, q, name, ancestry, found):
        from django_osm_locations.api.queries import found_as_typed

        source = {'name': name, 'ancestry': [{'name': a} for a in ancestry]}
        assert found_as_typed(q, source) is found

    def test_a_translation_counts(self):
        from django_osm_locations.api.queries import found_as_typed

        assert found_as_typed('Warsaw', {'name': 'Warszawa', 'names': {'en': 'Warsaw'}})


class TestAddressesTooEarly:
    @pytest.mark.parametrize('q', ['M', 'Ma', 'Mü', 'k.'])
    def test_one_or_two_letters_mean_no_address_yet(self, q):
        from django_osm_locations.api.queries import without_addresses_too_early

        assert without_addresses_too_early(['places', 'streets', 'addresses'], q) == [
            'places', 'streets']

    @pytest.mark.parametrize('q', ['Mar', 'M 1', '12', None, ''])
    def test_three_letters_or_a_digit_do(self, q):
        from django_osm_locations.api.queries import without_addresses_too_early

        names = ['places', 'streets', 'addresses']
        assert without_addresses_too_early(names, q) == names

    def test_addresses_asked_for_alone_are_searched(self):
        from django_osm_locations.api.queries import without_addresses_too_early

        assert without_addresses_too_early(['addresses'], 'Ma') == ['addresses']


class TestTimeout:
    def test_a_search_is_given_two_seconds(self):
        assert build_body({'q': 'krak'})[0]['timeout'] == '2s'

    def test_or_what_the_settings_say(self, settings):
        settings.LOCATIONS_SEARCH_TIMEOUT = '500ms'
        assert build_body({'q': 'krak'})[0]['timeout'] == '500ms'

    def test_or_no_limit(self, settings):
        settings.LOCATIONS_SEARCH_TIMEOUT = None
        assert 'timeout' not in build_body({'q': 'krak'})[0]


class TestBbox:
    def test_builds_a_bounding_box(self):
        clause = parse_bbox('-5,54,-4,55')
        box = clause['geo_bounding_box']['center']
        assert box['top_left'] == {'lon': -5.0, 'lat': 55.0}
        assert box['bottom_right'] == {'lon': -4.0, 'lat': 54.0}

    def test_none_when_absent(self):
        assert parse_bbox(None) is None

    @pytest.mark.parametrize('value', ['1,2,3', '1,2,3,4,5', 'a,b,c,d'])
    def test_rejects_malformed(self, value):
        with pytest.raises(QueryError):
            parse_bbox(value)


class TestNear:
    def test_builds_a_distance_clause(self):
        clause = parse_near('-4.48,54.15', '5km')
        assert clause['geo_distance']['distance'] == '5km'
        assert clause['geo_distance']['center'] == {'lon': -4.48, 'lat': 54.15}

    def test_radius_defaults(self):
        assert parse_near('0,0', None)['geo_distance']['distance'] == '10km'

    def test_rejects_malformed(self):
        with pytest.raises(QueryError):
            parse_near('1', '5km')


class TestPaging:
    def test_defaults(self):
        assert parse_page(None, None) == (1, 20)

    def test_caps_page_size(self):
        assert parse_page(1, 10_000)[1] == 200

    def test_as_far_as_the_index_pages(self):
        assert parse_page(50, 200) == (50, 200)
        assert parse_page(500, None) == (500, 20)

    @pytest.mark.parametrize('page,size', [(51, 200), (501, None), (10_001, 1), (51, 10_000)])
    def test_not_past_it(self, page, size):
        # OpenSearch refuses from + size past 10,000, which was a 500
        with pytest.raises(QueryError, match='10,000'):
            parse_page(page, size)

    @pytest.mark.parametrize('page,size', [('x', 10), (1, 'x'), (1, 0)])
    def test_rejects_junk(self, page, size):
        with pytest.raises(QueryError):
            parse_page(page, size)


class TestQuery:
    def test_match_all_without_parameters(self):
        assert build_query() == {'match_all': {}}

    def test_text_goes_to_must_so_it_scores(self):
        query = build_query(q='krakow')
        assert 'must' in query['bool']
        assert 'filter' not in query['bool']

    def test_within_is_a_filter_not_a_scorer(self):
        query = build_query(within='douglas')
        assert query['bool']['filter'] == [{'term': {'ancestry_slugs': 'douglas'}}]
        assert 'must' not in query['bool']

    def test_within_accepts_several_ancestors(self):
        filters = build_query(within='douglas,braddan')['bool']['filter']
        assert {'term': {'ancestry_slugs': 'douglas'}} in filters
        assert {'term': {'ancestry_slugs': 'braddan'}} in filters

    def test_within_an_ancestor_of_one_type(self):
        """Antwerpen is a city and the province around it, both antwerpen."""
        assert parse_within('places:antwerpen') == [{'nested': {'path': 'ancestry', 'query': {
            'bool': {'filter': [{'term': {'ancestry.level': 'place'}},
                                {'term': {'ancestry.slug': 'antwerpen'}}]}}}}]

    def test_within_of_both_kinds(self):
        filters = build_query(within='belgie, place-subareas:deurne')['bool']['filter']
        assert filters[0] == {'term': {'ancestry_slugs': 'belgie'}}
        assert filters[1]['nested']['query']['bool']['filter'][0] == {
            'term': {'ancestry.level': 'placesubarea'}}

    @pytest.mark.parametrize('value', ['addresses:lakowa-5', 'cities:antwerpen', ':antwerpen'])
    def test_within_a_type_no_ancestor_has(self, value):
        with pytest.raises(QueryError):
            parse_within(value)

    def test_text_and_filters_combine(self):
        query = build_query(q='abbey', within='douglas', bbox='-5,54,-4,55')
        assert len(query['bool']['must']) == 1
        assert len(query['bool']['filter']) == 2

    def test_name_is_weighted_above_ancestry(self):
        fields = build_query(q='x')['bool']['should'][0]['multi_match']['fields']
        assert fields[0].startswith('name.exact')
        assert 'ancestry_names' in fields

    def test_every_word_has_to_be_found(self):
        """
        "krakow, kazimierz": the Kazimierz in Kraków has both words, one in its
        name and one in its ancestry, and came 337th when either would do.
        """
        match = build_query(q='krakow, kazimierz')['bool']['must'][0]['multi_match']
        assert match['type'] == 'cross_fields'
        assert match['operator'] == 'and'
        assert set(match['fields']) == {'name', 'ancestry_names', 'ancestry_latin', 'names_all',
                                        'postal_names'}

    def test_relaxed_any_word_will_do_as_before(self):
        query = build_query(q='krakow, kazimierz', strict=False)
        assert 'should' not in query['bool']
        match = query['bool']['must'][0]['multi_match']
        assert match['type'] == 'best_fields'
        assert 'operator' not in match

    def test_a_word_found_whole_scores_above_a_prefix(self):
        """"Lublin" found whole, not only as the start of Lubliniec."""
        words = build_query(q='Elizy Orzeszkowej 1, Lublin')['bool']['should'][1]['multi_match']
        assert set(words['fields']) == {'name.words^2', 'place_names^2', 'ancestry_names.words',
                                        'ancestry_latin.words', 'names_all.words^0.5',
                                        'postal_names.words^0.5'}
        assert words['type'] == 'cross_fields'
        assert 'operator' not in words

    def test_found_whole_it_counts_for_more_than_once(self):
        """
        A city typed whole as the start of another street's name counts in
        two clauses: at 1.0 "Ulica 4 Karlovac" came out as Karlovačka 4 in
        Pula. Measured on nine packs, 1.25 and 1.5 changed nothing else.
        """
        from django_osm_locations.api import queries

        words = build_query(q='Ulica 4 Karlovac')['bool']['should'][1]['multi_match']
        assert words['boost'] == queries.WHOLE_WORD_BOOST
        assert 1.25 <= queries.WHOLE_WORD_BOOST <= 1.5

    def test_and_a_whole_translation_as_a_whole_name(self):
        fields = build_query(q='Warsaw')['bool']['should'][0]['multi_match']['fields']
        assert fields.index('names_all.exact^3') == 1

    def test_runs_of_words(self):
        assert word_runs('Berlin, Friedrichshain') == [
            'Berlin', 'Berlin Friedrichshain', 'Berlin, Friedrichshain', 'Friedrichshain']

    def test_and_as_typed_with_the_commas_a_name_has(self):
        """Portugal's merged parishes are named after the ones merged, commas and all."""
        runs = word_runs('Porto, Aldoar, Foz do Douro e Nevogilde')
        assert 'Aldoar, Foz do Douro e Nevogilde' in runs and 'Foz do Douro' in runs

    def test_a_mark_between_words_is_not_one(self):
        """Toulouse's quarters, named after their parts: nine words and four slashes."""
        runs = word_runs('Rangueil / Sauzelong / Jules-Julien / Pech-David / Pouvourville / Saouzelong Toulouse',
                         longest=6)
        assert 'Rangueil / Sauzelong / Jules-Julien / Pech-David / Pouvourville / Saouzelong' in runs
        assert not any(run.startswith('/') or run.endswith('/') for run in runs)

    def test_a_number_alone_is_no_name(self):
        assert word_runs('Floriańska 14/3') == ['Floriańska', 'Floriańska 14/3']

    def test_runs_are_not_longer_than_that(self):
        runs = word_runs('a b c d e f g h i j k l m n')
        assert 'a b c d e f g h i j k l' in runs and 'a b c d e f g h i j k l m' not in runs

    def test_relaxed_has_no_whole_words_to_add(self):
        """Anything with any word scores already; whole ones are for telling apart."""
        query = build_query(q='Elizy Orzeszkowej 1, Lublin', strict=False)
        assert len(query['bool']['must']) == 1 and 'should' not in query['bool']

    def test_what_is_required_and_what_scores(self):
        def asked(clause):
            return (clause.get('multi_match') or clause['bool']['should'][0]['multi_match'])['query']

        query = build_query(q='ul. al. Daszyńskiego 14/3, Kraków')['bool']
        # the house before the town is required whole: see whole_numbers
        assert [asked(c) for c in query['must']] == ['al. Daszyńskiego, Kraków', '14']
        assert query['should'][0]['multi_match']['query'] == 'aleja Daszyńskiego 14/3, Kraków'
        without = build_query(q='ul. al. Daszyńskiego 14/3, Kraków', relaxed=True)['bool']
        assert [asked(c) for c in without['must']] == ['Daszyńskiego, Kraków', '14']

    @pytest.mark.parametrize('q,numbers,rest', [
        ('1 Shop Street, Galway', ['1'], 'Shop Street, Galway'),
        ('Shop Street 1, Galway', ['1'], 'Shop Street, Galway'),
        ('Gajcego 14a Łódź', ['14a'], 'Gajcego Łódź'),
        # the last word may still be being typed: 1 is the start of 12
        ('Shop Street 1', [], 'Shop Street 1'),
        # a name, not a house
        ('Aleja 1000-lecia 5', [], 'Aleja 1000-lecia 5'),
        ('Galway', [], 'Galway'),
    ])
    def test_a_number_before_other_words_is_whole(self, q, numbers, rest):
        """"1 Shop Street, Galway" found the 1 of "Townparks 1st Division", in Tuam."""
        assert whole_numbers(q) == (numbers, rest)

    def test_a_whole_number_is_asked_of_the_whole_words(self):
        must = build_query(q='1 Shop Street, Galway')['bool']['must']
        assert must[0]['multi_match']['query'] == 'Shop Street, Galway'
        whole, *written = must[1]['bool']['should']
        assert whole['multi_match']['query'] == '1'
        assert all(field.endswith('.words') for field in whole['multi_match']['fields'])
        # Townparks 1st Division, an ancestor of Shop Street in Tuam, is not 1
        ancestry = [value for field, value in self.written(must[1]) if field == 'ancestry_names.words']
        assert ancestry and not re.fullmatch(ancestry[0], '1st')

    @staticmethod
    def written(clause):
        return [(field, body['value']) for c in clause['bool']['should'][1:] for field, body in c['regexp'].items()]

    @pytest.mark.parametrize('word', ['14a', '14b', '14bis', '14ter', '14quater'])
    def test_or_the_house_it_is_with_a_letter(self, word):
        """Floriańska 14, then 14a: the house after it."""
        assert all(re.fullmatch(value, word) for _, value in self.written(whole_number_clause('14')))

    @pytest.mark.parametrize('word', ['140', '14ab', '1400'])
    def test_not_another_number(self, word):
        assert not any(re.fullmatch(value, word) for _, value in self.written(whole_number_clause('14')))

    @pytest.mark.parametrize('number,word', [('34', '34th'), ('1', '1st'), ('1', '1er'), ('2', '2nd'), ('3', '3eme')])
    def test_in_its_own_name_the_ordinal_it_is_written_as(self, number, word):
        """West 34th Street typed "W 34 St", Rue du 1er Mai typed "Rue du 1 Mai"."""
        found = {field for field, value in self.written(whole_number_clause(number)) if re.fullmatch(value, word)}
        assert found == {'name.words', 'names_all.words'}

    @pytest.mark.parametrize('q', [' ', ',', ' , '])
    def test_a_blank_query_finds_nothing_and_does_not_fail(self, q):
        """With nothing required there was no clause, and the query matched everything."""
        must = build_query(q=q)['bool']['must']
        assert [list(c) for c in must] == [['multi_match']]
        build_body({'q': q})

    def test_a_number_typed_with_its_letter_is_that_house(self):
        assert whole_number_clause('12a') == {
            'multi_match': {'query': '12a', 'fields': WHOLE_WORD_FIELDS, 'type': 'best_fields'}}

    @pytest.mark.parametrize('word,forms', [
        ('Aeulestrasse', ['Aulestrasse']), ('Koebenhavn', ['Kobenhavn']), ('Aalekistevej', ['Alekistevej']),
        ('Muenchen', ['Munchen']), ('Rue', []), ('Gajcego', []), ('Floriańska', []),
        # a pair spelt so beside one typed for a letter: Saarbrücken, Læsø (the index keeps æ as ae)
        ('Saarbruecken', ['Saarbrucken', 'Sarbruecken', 'Sarbrucken']), ('Laesoe', ['Laeso', 'Lasoe', 'Laso']),
        # too short folded: the start of every name so spelt
        ('Haag', []), ('Aach', []), ('Goes', []),
        # the ue of au, eu and qu is no ü
        ('Bauer', []), ('Neue', []), ('Feuer', []), ('Quelle', []), ("Queen's", []),
        # nor one that ends a word
        ('Avenue', []), ('Montague', []),
        ("dell'Aeroporto", ["dell'Aroporto"]),
    ])
    def test_letters_typed_as_two_are_read_as_one(self, word, forms):
        """The index folds ä to a and ø to o: Äulestrasse is aulestrasse there, and Aeulestrasse no word."""
        assert folded_forms(word) == forms

    def test_each_word_as_typed_or_folded(self):
        """Åboulevarden's aa is an å, and Aarhus is spelt so."""
        assert folded_forms('Aeulestrasse 22, Vaduz') == ['Aulestrasse 22, Vaduz']
        assert folded_forms('Aaboulevarden 5, Aarhus') == [
            'Aboulevarden 5, Aarhus', 'Aaboulevarden 5, Arhus', 'Aboulevarden 5, Arhus']
        assert folded_forms('Gajcego 14, Łódź') == []

    def test_no_more_forms_than_the_most(self):
        q = 'Aeulestrasse Muehleweg Schoenbuehl Koebenhavn Aalborg Aarhus'
        forms = folded_forms(q)
        assert len(forms) == 8 and q not in forms
        # the fewest folded first: one word each
        assert forms[0] == 'Aulestrasse Muehleweg Schoenbuehl Koebenhavn Aalborg Aarhus'

    def test_relaxed_any_word_of_what_is_required(self):
        """A flat number would find every house 3 in the country."""
        query = build_query(q='Floriańska 14 m. 3', strict=False)
        assert query['bool']['must'][0]['multi_match']['query'] == 'Floriańska 14'


class TestTwins:
    """Deurne, a point, and Deurne, the district of Antwerpen around it."""

    def test_search_leaves_the_point_out(self):
        body, _, _ = build_body({'q': 'Antwerpen, Deurne'})
        must_not = body['query']['function_score']['query']['bool']['must_not']
        assert {'exists': {'field': 'twin_of'}} in must_not

    def test_unless_the_districts_are_not_searched(self):
        body, _, _ = build_body({'q': 'Deurne'}, types=['places'])
        assert 'must_not' not in body['query']['function_score']['query']['bool']

    def test_a_listing_has_both(self):
        body, _, _ = build_body({'within': 'antwerpen'})
        assert 'must_not' not in body['query']['bool']


class TestSort:
    def test_relevance_by_default_with_a_query(self):
        assert build_sort(None, has_query=True) == ['_score']

    def test_size_by_default_without_a_query(self):
        """Relevance is meaningless with no query, so biggest first."""
        assert build_sort(None, has_query=False)[0]['area']['order'] == 'desc'

    def test_by_name(self):
        assert build_sort('name', True)[0]['name.keyword']['order'] == 'asc'

    @pytest.mark.parametrize('order', [None, 'size', 'name'])
    def test_sorts_tolerate_indexes_without_the_field(self, order):
        """
        A cross-type search spans indexes with different mappings -- places have
        area, streets have length -- and sorting on a field one of them does not
        define is a 400 from OpenSearch without unmapped_type.
        """
        for clause in build_sort(order, has_query=False):
            if isinstance(clause, dict):
                for options in clause.values():
                    assert 'unmapped_type' in options


class TestBody:
    def test_paging_becomes_from_and_size(self):
        body, page, page_size = build_body({'page': '3', 'page_size': '10'})
        assert (body['from'], body['size']) == (20, 10)
        assert (page, page_size) == (3, 10)

    def test_geometry_excluded_by_default(self):
        body, _, _ = build_body({})
        # and a town's postcodes, thousands of them
        assert body['_source']['excludes'] == ['geometry', 'postcodes']

    def test_geometry_included_on_request(self):
        body, _, _ = build_body({'geometry': 'true'})
        # and still not a town's postcodes
        assert body['_source'] == {'excludes': ['postcodes']}

    def test_total_hits_are_tracked(self):
        body, _, _ = build_body({})
        assert body['track_total_hits'] is True


class TestPrefer:
    """A point the nearer results are worth more: a preference, not a filter."""

    def functions(self, **params):
        return build_body(dict(params, q='florianska'))[0]['query']['function_score']['functions']

    def nearer(self, **params):
        return [f for f in self.functions(**params) if 'script_score' in f]

    def test_nothing_without_it(self):
        assert self.nearer() == []

    def test_a_function_and_no_filter(self):
        body = build_body({'q': 'florianska', 'prefer': '19.94,50.06'})[0]
        assert len(self.nearer(prefer='19.94,50.06')) == 1
        assert 'filter' not in body['query']['function_score']['query']['bool']

    def test_the_point_is_given_as_lat_lon(self):
        params = self.nearer(prefer='19.94, 50.06')[0]['script_score']['script']['params']
        assert params['origin'] == '50.06,19.94'

    def test_a_far_result_keeps_most_of_its_score(self):
        from django_osm_locations.api.queries import PREFER

        script = self.nearer(prefer='19.94,50.06')[0]['script_score']['script']
        assert script['params']['floor'] == PREFER['floor'] >= 0.5
        assert 'params.floor + (1 - params.floor) * decayGeoGauss' in script['source']

    def test_beside_near_which_still_filters(self):
        body = build_body({'q': 'florianska', 'prefer': '19.94,50.06',
                           'near': '19.94,50.06', 'radius': '5km'})[0]
        inner = body['query']['function_score']['query']['bool']
        assert 'geo_distance' in inner['filter'][0]

    @pytest.mark.parametrize('value', ['19.94', 'a,b', '19.94,50.06,3', '50.06,190', '19.94,95'])
    def test_rejects_malformed(self, value):
        with pytest.raises(QueryError, match='prefer'):
            build_body({'q': 'florianska', 'prefer': value})

    def test_a_mistake_is_reported_without_a_query_too(self):
        with pytest.raises(QueryError, match='prefer'):
            build_body({'prefer': 'here'})


class TestFields:
    def test_everything_but_geometry_by_default(self):
        assert build_body({'q': 'krak'})[0]['_source'] == {'excludes': ['geometry', 'postcodes']}

    def test_suggest_is_a_named_list(self):
        from django_osm_locations.api.queries import SUGGEST_FIELDS, parse_fields

        assert parse_fields('suggest') == list(SUGGEST_FIELDS)
        assert parse_fields('name, slug ,center') == ['name', 'slug', 'center']
        assert parse_fields(None) is None and parse_fields('') is None

    def test_suggest_among_other_names_is_a_mistake(self):
        with pytest.raises(QueryError, match='fields'):
            build_body({'q': 'krak', 'fields': 'suggest,osm'})

    def test_the_index_is_asked_for_what_they_are_made_from(self):
        """And for the names and ancestry, which the language and the typo stage read."""
        includes = build_body({'q': 'krak', 'fields': 'suggest'})[0]['_source']['includes']
        assert includes == ['ancestry', 'ancestry_latin', 'bbox', 'center', 'name', 'names',
                            'postal_names', 'slug', 'type']

    def test_geometry_only_when_asked_for_twice(self):
        without = build_body({'fields': 'name,geometry'})[0]['_source']['includes']
        with_it = build_body({'fields': 'name,geometry', 'geometry': 'true'})[0]['_source']['includes']
        assert 'geometry' not in without and 'geometry' in with_it


class TestFieldsOfAHit:
    def hit(self):
        return {'type': 'streets', 'slug': 'florianska-krakow', 'name': 'Floriańska',
                'names': None, 'score': 3.5,
                'ancestry': [{'level': 'country', 'slug': 'polska', 'name': 'Polska'},
                             {'level': 'place', 'slug': 'krakow', 'name': 'Kraków'}]}

    def test_only_those_asked_for_in_that_order(self):
        from django_osm_locations.api.views import add_country, add_path, only_fields

        hit = only_fields(add_country(add_path(self.hit())), ['name', 'path', 'country', 'score'])
        assert list(hit.items()) == [
            ('name', 'Floriańska'), ('path', ['Polska', 'Kraków', 'Floriańska']),
            ('country', 'polska'), ('score', 3.5)]

    def test_a_country_is_its_own(self):
        from django_osm_locations.api.views import add_country

        assert add_country({'type': 'countries', 'slug': 'polska'})['country'] == 'polska'

    def test_a_field_the_hit_has_not_is_null(self):
        from django_osm_locations.api.views import only_fields

        assert only_fields({'name': 'x'}, ['name', 'postcode']) == {'name': 'x', 'postcode': None}


class TestLongWords:
    """
    "Hafnarfjarðarkaupstaður", typed whole, is twenty-three letters, and the
    index holds the starts of words up to twenty: nothing had it.
    """

    @pytest.mark.parametrize('text,cut', [
        ('Hafnarfjarðarkaupstaður', 'Hafnarfjarðarkaupsta'),
        ('Lindarberg 82, Hafnarfjarðarkaupstaður', 'Lindarberg 82, Hafnarfjarðarkaupsta'),
        # ß is two letters folded, as the index folds it
        ('Straßenbahnhaltestelle 3', 'Straßenbahnhalteste 3'),
        ('Donaudampfschifffahrtsgesellschaft', 'Donaudampfschifffahr'),
        # twenty is still whole
        ('Abcdefghijklmnopqrst', 'Abcdefghijklmnopqrst'),
        ('Floriańska 14, Kraków', 'Floriańska 14, Kraków'),
        # a Hangul syllable is one letter to the index, though fold takes it apart
        ('서울특별시강남구', '서울특별시강남구'),
        # each Chinese character is a word of its own to the tokenizer
        ('北京市朝阳区建国门外大街1号国贸大厦写字楼', '北京市朝阳区建国门外大街1号国贸大厦写字楼'),
    ])
    def test_a_word_is_cut_to_the_longest_start_indexed(self, text, cut):
        assert within_the_prefixes(text) == cut

    def test_in_one_pass(self):
        """Anyone may type a word of thousands of letters."""
        import time
        start = time.perf_counter()
        assert within_the_prefixes('a' * 100000) == 'a' * 20
        assert time.perf_counter() - start < 1

    def test_the_strict_clause_asks_for_the_start(self):
        must = build_query(q='Lindarberg 82, Hafnarfjarðarkaupstaður')['bool']['must']
        # the house is required whole, apart: see whole_numbers
        assert must[0]['multi_match']['query'] == 'Lindarberg, Hafnarfjarðarkaupsta'

    def test_the_scoring_keeps_the_word_whole(self):
        should = build_query(q='Lindarberg 82, Hafnarfjarðarkaupstaður')['bool']['should']
        assert all('Hafnarfjarðarkaupstaður' in c['multi_match']['query'] for c in should[:2])


class TestTheFoldedFormChosen:
    """Of the forms that find anything, the first whose best hit has the words whole."""

    class Client:
        def __init__(self, answers):
            self.answers = answers

        def msearch(self, body):
            # one header and one body a form, the forms of "Laesoe" in their order
            assert len(body) == 2 * len(self.answers)
            return {'responses': [self.answers[form] for form in ('Laeso', 'Lasoe', 'Laso')]}

    @staticmethod
    def answer(*names):
        return {'hits': {'total': {'value': len(names)}, 'hits': [{'_source': {'name': n}} for n in names]}}

    def test_whole_words_before_a_start(self):
        from django_osm_locations.api.views import SearchView

        # the first finds a name it is only the start of; the last one it is whole
        client = self.Client({'Laeso': self.answer('Laesoby'), 'Lasoe': self.answer(), 'Laso': self.answer('Laso')})
        result, params = SearchView.folded(client, None, {'q': 'Laesoe'}, ['places'], ['a'], 1, {})
        assert params['q'] == 'Laso' and result['hits']['hits'][0]['_source']['name'] == 'Laso'

    def test_none_that_is_only_a_start(self):
        """"Coeurr" is Coeur mistyped, and folded the start of Courrières: the typo stage reads it as typed."""
        from django_osm_locations.api.views import SearchView

        client = self.Client({'Laeso': self.answer(), 'Lasoe': self.answer('Lasoeweg'), 'Laso': self.answer('Lasocin')})
        assert SearchView.folded(client, 'as typed', {'q': 'Laesoe'}, ['places'], ['a'], 1, {}) == (
            'as typed', {'q': 'Laesoe'})

    def test_nothing_found_folded_either(self):
        from django_osm_locations.api.views import SearchView

        client = self.Client({'Laeso': self.answer(), 'Lasoe': self.answer(), 'Laso': self.answer()})
        assert SearchView.folded(client, 'as typed', {'q': 'Laesoe'}, ['places'], ['a'], 1, {}) == (
            'as typed', {'q': 'Laesoe'})
