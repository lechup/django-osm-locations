"""
Every town of GeoNames looked for in a pack, as geonames_check.py did.
"""
import gzip
import json

import pytest

from django_osm_locations.quality import geonames


def geonames_line(gid, name, lat, lon, country, admin1, pop, code='PPL', ascii_name=None, alternates=''):
    fields = [''] * 19
    fields[0], fields[1], fields[2], fields[3] = str(gid), name, ascii_name or name, alternates
    fields[4], fields[5], fields[7], fields[8], fields[10], fields[14] = str(lat), str(lon), code, country, admin1, str(pop)
    return '\t'.join(fields) + '\n'


LINES = [
    geonames_line(1, 'Sarajevo', 43.8486, 18.3564, 'BA', '01', 696731, code='PPLC'),
    geonames_line(2, 'Tuzla', 44.5384, 18.6671, 'BA', '01', 110979, code='PPLA2'),
    geonames_line(3, 'Gornji Vakuf', 43.9381, 17.5883, 'BA', '01', 5000),
    geonames_line(4, 'Pale', 43.8167, 18.5694, 'BA', '02', 999),       # too few people
    geonames_line(5, 'Sarajevo Field', 43.8, 18.3, 'BA', '01', 5000, code='PPLX'),   # not a populated place
    geonames_line(6, 'Buffalo', 42.8865, -78.8784, 'US', 'NY', 278349, code='PPLA2'),
    geonames_line(7, 'San Juan', 18.4663, -66.1057, 'PR', '', 418140, code='PPLC'),
    geonames_line(8, 'London', 51.5085, -0.1257, 'GB', 'ENG', 8961989, code='PPLC'),
]


def doc(name, lat, lon, index='places', area=0, bbox=(), slug=None, names=None):
    return {'name': name, 'names': names or {}, 'slug': slug or name.lower(), 'center': {'lat': lat, 'lon': lon},
            'bbox': list(bbox), 'area': area, 'index': index}


class TestGeoNames:
    def test_populated_places_of_a_thousand_or_more(self):
        geo = geonames.load_geonames(LINES)
        assert [r['name'] for r in geo[('BA', None)]] == ['Sarajevo', 'Tuzla', 'Gornji Vakuf']
        assert [r['name'] for r in geo[('BA', '01')]] == ['Sarajevo', 'Tuzla', 'Gornji Vakuf']

    def test_which_rows_a_pack_is_asked_for(self):
        geo = geonames.load_geonames(LINES)
        assert [r['name'] for r in geonames.rows_for(geo, 'us-ny-2026-12-07')] == ['Buffalo']
        assert [r['name'] for r in geonames.rows_for(geo, 'us-pr-2026-12-07')] == ['San Juan']
        assert [r['name'] for r in geonames.rows_for(geo, 'gb-2026-11-23')] == ['London']


class TestATownFoundOrNot:
    def rows(self):
        return geonames.load_geonames(LINES)[('BA', None)]

    def test_inside_a_border_by_its_box(self):
        found = geonames.check(self.rows(), [
            doc('Sarajevo', 43.85, 18.40, area=141.5, bbox=(18.2, 43.8, 18.5, 43.9)),
            doc('Tuzla', 44.54, 18.67), doc('Gornji Vakuf', 43.94, 17.59)])
        assert (found['towns'], found['border'], found['point'], found.get('missing', 0)) == (3, 1, 2, 0)

    def test_a_namesake_too_far_is_missing_and_says_how_far(self):
        found = geonames.check(self.rows(), [
            doc('Sarajevo', 43.85, 18.36), doc('Tuzla', 44.54, 18.67), doc('Gornji Vakuf', 44.20, 17.59)])
        assert found['missing'] == 1
        [missing] = found['missing_list']
        assert (missing['name'], missing['namesake'], missing['namesake_km']) == ('Gornji Vakuf', 'gornji vakuf', 29.1)
        assert geonames.swallowed(found) == 1
        assert round(geonames.found_pct(found), 1) == 66.7

    def test_a_district_counts_as_found(self):
        found = geonames.check(self.rows(), [
            doc('Sarajevo', 43.85, 18.36, index='place-subareas'), doc('Tuzla', 44.54, 18.67)])
        assert found['subarea'] == 1
        assert found['missing_list'][0]['namesake'] is None

    def test_the_line_printed(self):
        found = geonames.check(self.rows(), [doc('Sarajevo', 43.85, 18.36)])
        assert geonames.summary_line('ba-2026-12-07', found).startswith(
            'ba-2026-12-07    towns      3  found  33.3%  missing     2  (namesake within 40 km:    0)  top: Tuzla 110979')


class TestNamesWrittenAnotherWay:
    def test_an_apostrophe_dropped_or_as_a_space(self):
        """Sant Agata of GeoNames is Sant'Agata 3 km off, as it was before apostrophes were dropped."""
        found = geonames.check(town('Sant Agata di Militello'), [doc("Sant'Agata di Militello", 40.027, -3.0)])
        assert (found.get('missing', 0), found.get('by_name_part', 0)) == (0, 0)

    @pytest.mark.parametrize('one, other', [
        ("Shepherd's Bush", 'Shepherds Bush'), ('Cassino d\u2019Alberi', "Cassino d'Alberi"),
        ('St. Georgen an der Gusen', 'Sankt Georgen an der Gusen'), ('Saint-Paul', 'St Paul'),
        ('Sainte-Marie', 'Ste. Marie'), ('Le Rœulx', 'Le Roeulx'), ('Iğdır', 'Igdir')])
    def test_folded_alike(self, one, other):
        assert geonames.fold(one) == geonames.fold(other)

    def test_saint_is_a_word_not_a_beginning(self):
        assert geonames.fold('Saintes') == 'saintes'


def town(name, pop=5000, lat=40.0, lon=-3.0, alternates=''):
    return geonames.load_geonames([geonames_line(1, name, lat, lon, 'ES', '01', pop, alternates=alternates)])[('ES', None)]


class TestUnderALongerName:
    @pytest.mark.parametrize('name, in_pack', [
        ('Caravaca', 'Caravaca de la Cruz'), ('Porto do Son', 'O Porto do Son'),
        ('Offenheim', 'Stutzheim-Offenheim'), ('Izabelin', 'Izabelin C'),
        ('Büyükçavuşlu', 'Büyük Çavuşlu'), ('Röchling-Höhe', 'Röchlinghöhe')])
    def test_found_and_counted_apart(self, name, in_pack):
        found = geonames.check(town(name), [doc(in_pack, 40.002, -3.0)])
        assert (found.get('missing', 0), found['point'], found['by_name_part']) == (0, 1, 1)

    def test_inside_its_border_s_box_with_its_centre_as_near_as_a_namesake_s(self):
        box = dict(area=850.0, bbox=(-3.3, 39.9, -2.9, 40.2))
        found = geonames.check(town('Caravaca'), [doc('Caravaca de la Cruz', 40.03, -3.0, **box)])
        assert (found.get('missing', 0), found['border']) == (0, 1)
        # 14 km off, a box that big holds other places too
        assert geonames.check(town('Caravaca'), [doc('Caravaca de la Cruz', 40.1, -3.1, **box)])['missing'] == 1
        assert geonames.check(town('Caravaca'), [doc('Caravaca', 40.1, -3.1, **box)]).get('missing', 0) == 0

    @pytest.mark.parametrize('name, in_pack', [
        ('Caravaca', 'East Caravaca'), ('Caravaca', 'Little Caravaca'), ('Caravaca', 'Neu-Caravaca'),
        ('Kiszewa', 'Stara Kiszewa'), ('Hempstead', 'Town of North Hempstead'),
        ('Wola', 'Wola Wielka'), ('Elkins Park', 'Elkins Park Gardens'), ('Hanover', 'Hanover North'),
        ('Brno', 'Brno-střed'), ('Lobeda', 'Lobeda-Altstadt'), ('Budapest', 'Budapest XI. kerület'),
        ('Praha', 'Praha 1'), ('Paris', 'Paris 4e Arrondissement'), ('Jauca', 'Jauca II'),
        ('Село', 'Нове Село'), ('Άγιος', 'Άνω Άγιος')])
    def test_not_under_a_word_that_makes_another_place(self, name, in_pack):
        assert geonames.check(town(name), [doc(in_pack, 40.0, -3.0)])['missing'] == 1

    @pytest.mark.parametrize('name, in_pack', [
        ('Metz', 'Montigny-lès-Metz'), ('Nancy', 'Villers-lès-Nancy'), ('Gusen', 'St. Georgen an der Gusen'),
        ('Thames', 'Kingston upon Thames'), ('Avon', 'Stratford-on-Avon')])
    def test_not_what_comes_after_near(self, name, in_pack):
        assert geonames.check(town(name), [doc(in_pack, 40.0, -3.0)])['missing'] == 1

    def test_not_by_an_article_or_an_abbreviation(self):
        """Los Angeles is LA and L.A. in GeoNames, Sète has an alternate that folds to St."""
        assert geonames.check(town('Los Angeles', alternates='LA,L.A.'), [doc('La Puente', 40.0, -3.0)])['missing'] == 1
        assert geonames.check(town('Sète', alternates='St'), [doc('Saint-Clair', 40.0, -3.0)])['missing'] == 1
        assert geonames.check(town('Son'), [doc('O Porto do Son', 40.0, -3.0)]).get('missing', 0) == 0

    def test_not_a_city(self):
        """More of a city's parts are named after it than any list of words tells."""
        found = geonames.check(town('Caravaca', pop=60000), [doc('Caravaca de la Cruz', 40.0, -3.0)])
        assert found['missing'] == 1

    def test_not_a_municipality_named_after_it_and_others(self):
        found = geonames.check(town('Bute'), [doc('Argyll and Bute', 40.0, -3.0, index='country-subareas',
                                                  area=6900.0, bbox=(-4.0, 39.0, -2.0, 41.0))])
        assert found['missing'] == 1

    def test_not_a_longer_name_further_than_a_namesake_may_be(self):
        """Waipio Acres, 6 km from Waipio: another place; the same name there would be the town."""
        found = geonames.check(town('Waipio'), [doc('Waipio Acres', 40.03, -3.0)])
        assert found['missing'] == 1
        assert geonames.check(town('Waipio'), [doc('Waipio', 40.03, -3.0)]).get('missing', 0) == 0

    def test_the_same_name_first(self):
        found = geonames.check(town('Caravaca'), [doc('Caravaca de la Cruz', 40.0, -3.0), doc('Caravaca', 40.02, -3.0)])
        assert (found.get('missing', 0), found.get('by_name_part', 0)) == (0, 0)

    def test_a_namesake_is_one_of_the_same_name(self):
        """What swallowed() counts is not changed by a place with a longer name."""
        found = geonames.check(town('Caravaca'), [doc('Caravaca de la Cruz', 40.05, -3.0), doc('Caravaca', 40.2, -3.0)])
        [missing] = found['missing_list']
        assert (missing['namesake'], missing['namesake_km']) == ('caravaca', 22.2)

    def test_by_another_of_its_names(self):
        found = geonames.check(town('Marseille 13', alternates='13e Arrondissement'),
                               [doc('Marseille 13e Arrondissement', 40.0, -3.0, index='place-subareas')])
        assert (found.get('missing', 0), found['subarea']) == (0, 1)


class TestADirectoryOfPacks:
    def test_each_pack_by_its_dump(self, tmp_path):
        for pack, docs in (('ba-2026-11-21', [doc('Sarajevo', 43.85, 18.36)]),
                           ('ba-2026-12-07', [doc('Sarajevo', 43.85, 18.36), doc('Tuzla', 44.54, 18.67)])):
            with gzip.open(str(tmp_path / (pack + '.jsonl.gz')), 'wt') as f:
                f.writelines(json.dumps(d) + '\n' for d in docs)
        report = geonames.check_dir(geonames.load_geonames(LINES), str(tmp_path))
        assert {pack: r['missing'] for pack, r in report.items()} == {'ba-2026-11-21': 2, 'ba-2026-12-07': 1}

    def test_the_command(self, tmp_path):
        from django.core.management import call_command

        (tmp_path / 'cities500.txt').write_text(''.join(LINES), encoding='utf-8')
        packs = tmp_path / 'geo'
        packs.mkdir()
        with gzip.open(str(packs / 'ba-2026-12-07.jsonl.gz'), 'wt') as f:
            f.write(json.dumps(doc('Sarajevo', 43.85, 18.36)) + '\n')
        out = tmp_path / 'geonames.json'
        call_command('locations_check_geonames', str(tmp_path / 'cities500.txt'), str(packs), str(out))
        assert json.loads(out.read_text())['ba-2026-12-07']['missing'] == 2
