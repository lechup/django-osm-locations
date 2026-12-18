"""
Questions written out by hand for the countries looked after most closely:
Poland and seventeen rich European countries (the user's plan of 2026-12-18).

The sampled checks ask what a pack happens to hold; these ask what everyone
knows is there -- the capital, the cities and their other names, districts,
streets and addresses a person from there would type -- and the way people
there type them: "Str." for Straße, "1e" for Eerste, Brussels' streets in one
language of the two, a number before the street in Britain and Ireland.

Each question is what is typed, and what it means in the data: a name as the
data writes it, and the city it is in, by the city's name in the data. A
question the data cannot answer is a finding: several were written knowing
the pack fails them (Aarhus and Malmö are only their municipalities, Fordon
and Lobeda are missing), so the fix shows when it comes.

``places``: (typed, the place, region or country's name in the data[, a
  region it is in, where a namesake elsewhere would pass for it]); the country
  of that name, else the most populous of them, is the one meant.
``districts``: (typed, the district's name in the data, its city). A district
  under a fuller name is the district: Wrzeszcz is Wrzeszcz Górny.
``streets``: (typed, the street's name in the data, its city).
``addresses``: (typed, the street's name in the data, the house number, its
  city); one the data does not have is noted, not failed.
``levels``: (admin_level, how many there should be, what they are, from
  whom), regions and municipalities counted as divisions and places alike
  (Berlin and Hamburg are places at level 4); checked when ``exact``.
``country``: the country's name, by language, first in a result's path.
``cities``: Poland's ten largest by population, as GUS counts them.

Each question is asked again without its diacritics, when that differs.
"""
import re


def _pl():
    cities = ['Warszawa', 'Kraków', 'Wrocław', 'Łódź', 'Poznań', 'Gdańsk', 'Szczecin',
              'Bydgoszcz', 'Lublin', 'Białystok']
    districts = [('Warszawa', 'Mokotów'), ('Warszawa', 'Ursynów'), ('Warszawa', 'Wola'),
                 ('Warszawa', 'Praga-Północ'), ('Warszawa', 'Żoliborz'), ('Kraków', 'Kazimierz'),
                 ('Kraków', 'Nowa Huta'), ('Kraków', 'Podgórze'), ('Gdańsk', 'Wrzeszcz'),
                 ('Gdańsk', 'Oliwa'), ('Wrocław', 'Krzyki'), ('Wrocław', 'Biskupin'),
                 ('Poznań', 'Jeżyce'), ('Poznań', 'Łazarz'), ('Łódź', 'Bałuty'), ('Łódź', 'Widzew'),
                 ('Szczecin', 'Pogodno'), ('Lublin', 'Czechów'),
                 # GeoNames has Fordon, 70,000 people; the pack does not (2026-12-18)
                 ('Bydgoszcz', 'Fordon')]
    streets = [('Kraków', 'Floriańska'), ('Kraków', 'Grodzka'), ('Warszawa', 'Marszałkowska'),
               ('Warszawa', 'Nowy Świat'), ('Warszawa', 'Krakowskie Przedmieście'),
               ('Warszawa', 'Aleje Jerozolimskie'), ('Gdańsk', 'Długa'), ('Poznań', 'Półwiejska'),
               ('Wrocław', 'Świdnicka'), ('Łódź', 'Piotrkowska'), ('Lublin', 'Krakowskie Przedmieście'),
               ('Białystok', 'Lipowa'), ('Kraków', 'Aleja 3 Maja'), ('Warszawa', 'Aleja 3 Maja')]
    addresses = [('Wiejska', '4', 'Warszawa'), ('Plac Defilad', '1', 'Warszawa'),
                 ('Rynek Główny', '1', 'Kraków'), ('Piotrkowska', '104', 'Łódź'),
                 ('Floriańska', '1', 'Kraków'), ('Marszałkowska', '1', 'Warszawa'),
                 ('Długa', '46', 'Gdańsk'), ('Świdnicka', '1', 'Wrocław')]
    return {
        'cities': cities,
        'places': [('Warszawa', 'Warszawa'), ('Polska', 'Polska'),
                   ('Warsaw', 'Warszawa'), ('Warschau', 'Warszawa'), ('Breslau', 'Wrocław'),
                   ('Danzig', 'Gdańsk'), ('Posen', 'Poznań'), ('Stettin', 'Szczecin'),
                   ('Krakau', 'Kraków')],
        'districts': [('{}, {}'.format(c, d), d, c) for c, d in districts],
        'streets': [('{} {}'.format(s, c), s, c) for c, s in streets],
        'addresses': [('{} {}, {}'.format(s, n, c), s, n, c) for s, n, c in addresses],
        'levels': [(4, 16, 'voivodeships', 'GUS 2026', True),
                   (6, 380, 'powiats and cities with powiat rights', 'GUS 2026', False),
                   (7, 2477, 'gminas', 'GUS 2026', False)],
        'country': {'en': 'Poland', 'de': 'Polen', 'uk': 'Польща'},
        'country_q': 'Floriańska 1, Kraków',
    }


KNOWN = {
    'pl': _pl(),

    'de': {
        'places': [('Berlin', 'Berlin'), ('Deutschland', 'Deutschland'), ('Hamburg', 'Hamburg'),
                   ('München', 'München'), ('Munich', 'München'), ('Muenchen', 'München'),
                   ('Köln', 'Köln'), ('Cologne', 'Köln'), ('Koeln', 'Köln'),
                   ('Frankfurt am Main', 'Frankfurt am Main'), ('Nuremberg', 'Nürnberg'),
                   ('Hanover', 'Hannover'), ('Duesseldorf', 'Düsseldorf'), ('Bavaria', 'Bayern')],
        'districts': [('Berlin, Kreuzberg', 'Kreuzberg', 'Berlin'),
                      ('Berlin, Prenzlauer Berg', 'Prenzlauer Berg', 'Berlin'),
                      ('Berlin, Charlottenburg', 'Charlottenburg', 'Berlin'),
                      ('Berlin, Neukölln', 'Neukölln', 'Berlin'),
                      ('Hamburg, Altona', 'Altona', 'Hamburg'),
                      ('Hamburg, St. Pauli', 'St. Pauli', 'Hamburg'),
                      ('Hamburg, Eppendorf', 'Eppendorf', 'Hamburg'),
                      ('München, Schwabing', 'Schwabing', 'München'),
                      ('München, Maxvorstadt', 'Maxvorstadt', 'München'),
                      ('München, Haidhausen', 'Haidhausen', 'München'),
                      ('Köln, Ehrenfeld', 'Ehrenfeld', 'Köln'),
                      ('Köln, Deutz', 'Deutz', 'Köln'),
                      ('Frankfurt, Sachsenhausen', 'Sachsenhausen', 'Frankfurt am Main'),
                      ('Frankfurt am Main, Bornheim', 'Bornheim', 'Frankfurt am Main'),
                      ('Leipzig, Connewitz', 'Connewitz', 'Leipzig'),
                      ('Stuttgart, Bad Cannstatt', 'Bad Cannstatt', 'Stuttgart'),
                      # GeoNames has Lobeda; the pack does not (2026-12-18)
                      ('Jena, Lobeda', 'Lobeda', 'Jena')],
        'streets': [('Unter den Linden Berlin', 'Unter den Linden', 'Berlin'),
                    ('Kurfürstendamm Berlin', 'Kurfürstendamm', 'Berlin'),
                    ('Friedrichstraße Berlin', 'Friedrichstraße', 'Berlin'),
                    ('Friedrichstr. Berlin', 'Friedrichstraße', 'Berlin'),
                    ('Kurfuerstendamm Berlin', 'Kurfürstendamm', 'Berlin'),
                    ('Jungfernstieg Hamburg', 'Jungfernstieg', 'Hamburg'),
                    ('Reeperbahn Hamburg', 'Reeperbahn', 'Hamburg'),
                    ('Maximilianstraße München', 'Maximilianstraße', 'München'),
                    ('Leopoldstraße München', 'Leopoldstraße', 'München'),
                    ('Schildergasse Köln', 'Schildergasse', 'Köln'),
                    ('Hohe Straße Köln', 'Hohe Straße', 'Köln'),
                    ('Zeil Frankfurt', 'Zeil', 'Frankfurt am Main'),
                    ('Königsallee Düsseldorf', 'Königsallee', 'Düsseldorf'),
                    ('Königstraße Stuttgart', 'Königstraße', 'Stuttgart'),
                    ('Prager Straße Dresden', 'Prager Straße', 'Dresden'),
                    ('Grimmaische Straße Leipzig', 'Grimmaische Straße', 'Leipzig')],
        'addresses': [('Willy-Brandt-Straße 1, Berlin', 'Willy-Brandt-Straße', '1', 'Berlin'),
                      ('Willy-Brandt-Str. 1, 10557 Berlin', 'Willy-Brandt-Straße', '1', 'Berlin'),
                      ('Platz der Republik 1, Berlin', 'Platz der Republik', '1', 'Berlin'),
                      ('Unter den Linden 77, Berlin', 'Unter den Linden', '77', 'Berlin'),
                      ('Marienplatz 8, München', 'Marienplatz', '8', 'München'),
                      ('Rathausmarkt 1, Hamburg', 'Rathausmarkt', '1', 'Hamburg'),
                      ('Römerberg 23, Frankfurt am Main', 'Römerberg', '23', 'Frankfurt am Main'),
                      ('Augustusplatz 9, Leipzig', 'Augustusplatz', '9', 'Leipzig'),
                      ('Domkloster 4, Köln', 'Domkloster', '4', 'Köln')],
        'levels': [(4, 16, 'Länder', 'Destatis', True)],
        'country': {'en': 'Germany', 'pl': 'Niemcy', 'fr': 'Allemagne'},
    },

    'at': {
        'places': [('Wien', 'Wien'), ('Vienna', 'Wien'), ('Österreich', 'Österreich'),
                   ('Graz', 'Graz'), ('Linz', 'Linz'), ('Salzburg', 'Salzburg'),
                   ('Innsbruck', 'Innsbruck'), ('Klagenfurt', 'Klagenfurt am Wörthersee'),
                   ('Styria', 'Steiermark'), ('Carinthia', 'Kärnten'), ('Tyrol', 'Tirol'),
                   ('Lower Austria', 'Niederösterreich')],
        'districts': [('Wien, Leopoldstadt', 'Leopoldstadt', 'Wien'),
                      ('Wien, Innere Stadt', 'Innere Stadt', 'Wien'),
                      ('Wien, Favoriten', 'Favoriten', 'Wien'),
                      ('Wien, Döbling', 'Döbling', 'Wien'),
                      ('Wien, Ottakring', 'Ottakring', 'Wien'),
                      ('Wien, Hietzing', 'Hietzing', 'Wien'),
                      ('Wien, Grinzing', 'Grinzing', 'Wien'),
                      ('Graz, Lend', 'Lend', 'Graz'),
                      ('Graz, Jakomini', 'Jakomini', 'Graz'),
                      ('Linz, Urfahr', 'Urfahr', 'Linz'),
                      ('Salzburg, Lehen', 'Lehen', 'Salzburg'),
                      ('Innsbruck, Wilten', 'Wilten', 'Innsbruck')],
        'streets': [('Kärntner Straße Wien', 'Kärntner Straße', 'Wien'),
                    ('Kaerntner Strasse Wien', 'Kärntner Straße', 'Wien'),
                    ('Mariahilfer Straße Wien', 'Mariahilfer Straße', 'Wien'),
                    ('Mariahilfer Str. Wien', 'Mariahilfer Straße', 'Wien'),
                    ('Graben Wien', 'Graben', 'Wien'),
                    ('Opernring Wien', 'Opernring', 'Wien'),
                    ('Getreidegasse Salzburg', 'Getreidegasse', 'Salzburg'),
                    ('Herrengasse Graz', 'Herrengasse', 'Graz'),
                    ('Maria-Theresien-Straße Innsbruck', 'Maria-Theresien-Straße', 'Innsbruck'),
                    ('Landstraße Linz', 'Landstraße', 'Linz')],
        'addresses': [('Ballhausplatz 2, Wien', 'Ballhausplatz', '2', 'Wien'),
                      ('Ballhausplatz 2, 1010 Wien', 'Ballhausplatz', '2', 'Wien'),
                      ('Dr.-Karl-Renner-Ring 3, Wien', 'Dr.-Karl-Renner-Ring', '3', 'Wien'),
                      ('Opernring 2, Wien', 'Opernring', '2', 'Wien'),
                      ('Stephansplatz 3, Wien', 'Stephansplatz', '3', 'Wien'),
                      ('Getreidegasse 9, Salzburg', 'Getreidegasse', '9', 'Salzburg'),
                      ('Hauptplatz 1, Graz', 'Hauptplatz', '1', 'Graz'),
                      ('Hauptplatz 1, Linz', 'Hauptplatz', '1', 'Linz')],
        'levels': [(4, 9, 'Bundesländer', 'Statistik Austria', True)],
        'country': {'en': 'Austria', 'fr': 'Autriche', 'pl': 'Austria'},
    },

    'ch': {
        'places': [('Bern', 'Bern'), ('Berne', 'Bern'), ('Zürich', 'Zürich'), ('Zurich', 'Zürich'),
                   ('Zuerich', 'Zürich'), ('Genève', 'Genève'), ('Genf', 'Genève'),
                   ('Geneva', 'Genève'), ('Basel', 'Basel'), ('Bâle', 'Basel'),
                   ('Lausanne', 'Lausanne'), ('Lucerne', 'Luzern'), ('Lugano', 'Lugano'),
                   ('Biel', 'Biel/Bienne'), ('Bienne', 'Biel/Bienne'), ('Neuenburg', 'Neuchâtel'),
                   ('Sitten', 'Sion'), ('Tessin', 'Ticino'), ('Wallis', 'Valais/Wallis')],
        'districts': [('Zürich, Wiedikon', 'Wiedikon', 'Zürich'),
                      ('Zürich, Oerlikon', 'Oerlikon', 'Zürich'),
                      ('Zürich, Altstetten', 'Altstetten', 'Zürich'),
                      ('Zürich, Seefeld', 'Seefeld', 'Zürich'),
                      ('Zürich, Höngg', 'Höngg', 'Zürich'),
                      ('Bern, Länggasse', 'Länggasse', 'Bern'),
                      ('Bern, Bümpliz', 'Bümpliz', 'Bern'),
                      ('Bern, Kirchenfeld', 'Kirchenfeld', 'Bern'),
                      ('Basel, Kleinbasel', 'Altstadt Kleinbasel', 'Basel'),
                      ('Basel, Gundeldingen', 'Gundeldingen', 'Basel'),
                      ('Genève, Plainpalais', 'Plainpalais', 'Genève'),
                      ('Genève, Eaux-Vives', 'Eaux-Vives', 'Genève'),
                      ('Genève, Pâquis', 'Pâquis', 'Genève'),
                      ('Lausanne, Ouchy', 'Ouchy', 'Lausanne')],
        'streets': [('Bahnhofstrasse Zürich', 'Bahnhofstrasse', 'Zürich'),
                    ('Bahnhofstraße Zürich', 'Bahnhofstrasse', 'Zürich'),
                    ('Langstrasse Zürich', 'Langstrasse', 'Zürich'),
                    ('Niederdorfstrasse Zürich', 'Niederdorfstrasse', 'Zürich'),
                    ('Kramgasse Bern', 'Kramgasse', 'Bern'),
                    ('Marktgasse Bern', 'Marktgasse', 'Bern'),
                    ('Freie Strasse Basel', 'Freie Strasse', 'Basel'),
                    ('Rue du Rhône Genève', 'Rue du Rhône', 'Genève'),
                    ('Rue du Rhône Genf', 'Rue du Rhône', 'Genève'),
                    ('Rue de Bourg Lausanne', 'Rue de Bourg', 'Lausanne'),
                    ('Via Nassa Lugano', 'Via Nassa', 'Lugano')],
        'addresses': [('Bundesplatz 3, Bern', 'Bundesplatz', '3', 'Bern'),
                      ('Bundesplatz 3, 3003 Bern', 'Bundesplatz', '3', 'Bern'),
                      ('Kramgasse 49, Bern', 'Kramgasse', '49', 'Bern'),
                      ('Bahnhofstrasse 45, Zürich', 'Bahnhofstrasse', '45', 'Zürich'),
                      ('Bahnhofstr. 45, Zürich', 'Bahnhofstrasse', '45', 'Zürich'),
                      ('Marktplatz 9, Basel', 'Marktplatz', '9', 'Basel'),
                      ("Rue de l'Hôtel-de-Ville 2, Genève", "Rue de l'Hôtel-de-Ville", '2', 'Genève'),
                      ('Place de la Palud 2, Lausanne', 'Place de la Palud', '2', 'Lausanne')],
        'levels': [(4, 26, 'cantons', 'BFS', True)],
        'country': {'en': 'Switzerland', 'fr': 'Suisse', 'it': 'Svizzera'},
    },

    'li': {
        'places': [('Vaduz', 'Vaduz'), ('Liechtenstein', 'Liechtenstein'), ('Schaan', 'Schaan'),
                   ('Triesen', 'Triesen'), ('Balzers', 'Balzers'), ('Eschen', 'Eschen'),
                   ('Mauren', 'Mauren'), ('Triesenberg', 'Triesenberg'), ('Ruggell', 'Ruggell'),
                   ('Gamprin', 'Gamprin'), ('Schellenberg', 'Schellenberg'), ('Planken', 'Planken'),
                   ('Malbun', 'Malbun'), ('Nendeln', 'Nendeln'), ('Schaanwald', 'Schaanwald')],
        'streets': [('Städtle Vaduz', 'Städtle', 'Vaduz'),
                    ('Äulestrasse Vaduz', 'Äulestrasse', 'Vaduz'),
                    ('Aeulestrasse Vaduz', 'Äulestrasse', 'Vaduz'),
                    ('Landstrasse Schaan', 'Landstrasse', 'Schaan'),
                    ('Peter-Kaiser-Platz Vaduz', 'Peter-Kaiser-Platz', 'Vaduz')],
        'addresses': [('Peter-Kaiser-Platz 1, Vaduz', 'Peter-Kaiser-Platz', '1', 'Vaduz'),
                      ('Peter-Kaiser-Platz 1, 9490 Vaduz', 'Peter-Kaiser-Platz', '1', 'Vaduz'),
                      ('Städtle 32, Vaduz', 'Städtle', '32', 'Vaduz')],
        'levels': [(8, 11, 'Gemeinden', 'Amt für Statistik', True)],
        'country': {'en': 'Liechtenstein', 'pl': 'Liechtenstein'},
    },

    'lu': {
        # Lëtzebuerg is the country's name in Luxembourgish, and the city's; Luxemburg both
        # in German, once the country carries its names: the country comes first
        'places': [('Luxembourg', 'Luxembourg'), ('Lëtzebuerg', 'Lëtzebuerg'),
                   ('Luxemburg', 'Lëtzebuerg'), ('Esch-sur-Alzette', 'Esch-sur-Alzette'),
                   ('Esch-Uelzecht', 'Esch-sur-Alzette'), ('Differdange', 'Differdange'),
                   ('Déifferdeng', 'Differdange'), ('Dudelange', 'Dudelange'),
                   ('Ettelbruck', 'Ettelbruck'), ('Diekirch', 'Diekirch'),
                   ('Echternach', 'Echternach'), ('Clervaux', 'Clervaux'), ('Wiltz', 'Wiltz')],
        'districts': [('Luxembourg, Kirchberg', 'Kirchberg', 'Luxembourg'),
                      ('Luxembourg, Limpertsberg', 'Limpertsberg', 'Luxembourg'),
                      ('Luxembourg, Belair', 'Belair', 'Luxembourg'),
                      ('Luxembourg, Gare', 'Gare', 'Luxembourg'),
                      ('Luxembourg, Grund', 'Grund', 'Luxembourg'),
                      ('Luxembourg, Clausen', 'Clausen', 'Luxembourg'),
                      ('Luxembourg, Bonnevoie', 'Bonnevoie', 'Luxembourg'),
                      ('Luxembourg, Ville-Haute', 'Ville-Haute', 'Luxembourg'),
                      ('Esch-sur-Alzette, Belval', 'Belval', 'Esch-sur-Alzette')],
        'streets': [('Grand-Rue Luxembourg', 'Grand-Rue', 'Luxembourg'),
                    ('Avenue de la Liberté Luxembourg', 'Avenue de la Liberté', 'Luxembourg'),
                    ('Boulevard Royal Luxembourg', 'Boulevard Royal', 'Luxembourg'),
                    ("Place d'Armes Luxembourg", "Place d'Armes", 'Luxembourg'),
                    ('Rue du Marché-aux-Herbes Luxembourg', 'Rue du Marché-aux-Herbes', 'Luxembourg'),
                    ("Rue de l'Alzette Esch-sur-Alzette", "Rue de l'Alzette", 'Esch-sur-Alzette')],
        'addresses': [('Rue du Marché-aux-Herbes 23, Luxembourg', 'Rue du Marché-aux-Herbes', '23', 'Luxembourg'),
                      ('23 Rue du Marché-aux-Herbes, Luxembourg', 'Rue du Marché-aux-Herbes', '23', 'Luxembourg'),
                      ('23 Rue du Marché-aux-Herbes, L-1728 Luxembourg', 'Rue du Marché-aux-Herbes', '23', 'Luxembourg'),
                      ('Boulevard Royal 2, Luxembourg', 'Boulevard Royal', '2', 'Luxembourg'),
                      ('Avenue de la Liberté 19, Luxembourg', 'Avenue de la Liberté', '19', 'Luxembourg'),
                      ('Place Guillaume II 2, Luxembourg', 'Place Guillaume II', '2', 'Luxembourg')],
        'levels': [(8, 100, 'communes', 'STATEC', True)],
        'country': {'en': 'Luxembourg', 'de': 'Luxemburg', 'pl': 'Luksemburg'},
    },

    'mc': {
        'places': [('Monaco', 'Monaco'), ('Monte-Carlo', 'Monte-Carlo'), ('Munegu', 'Monaco')],
        'districts': [('Monaco, Monte-Carlo', 'Monte-Carlo', 'Monaco'),
                      ('Monaco, La Condamine', 'La Condamine', 'Monaco'),
                      ('Monaco, Fontvieille', 'Fontvieille', 'Monaco'),
                      ('Monaco, Monaco-Ville', 'Monaco-Ville', 'Monaco'),
                      ('Monaco, Larvotto', 'Larvotto', 'Monaco'),
                      ('Monaco, Jardin Exotique', 'Jardin Exotique', 'Monaco')],
        'streets': [('Boulevard Princesse Charlotte Monaco', 'Boulevard Princesse Charlotte', 'Monaco'),
                    ('Avenue de Monte-Carlo Monaco', 'Avenue de Monte-Carlo', 'Monaco'),
                    ('Boulevard des Moulins Monaco', 'Boulevard des Moulins', 'Monaco'),
                    ('Rue Grimaldi Monaco', 'Rue Grimaldi', 'Monaco'),
                    ("Avenue d'Ostende Monaco", "Avenue d'Ostende", 'Monaco'),
                    ('Avenue Princesse Grace Monaco', 'Avenue Princesse Grace', 'Monaco')],
        'addresses': [],
        'country': {'en': 'Monaco', 'pl': 'Monako', 'de': 'Monaco'},
    },

    'sm': {
        # San Marino is the country; its city is Città di San Marino
        'places': [('San Marino', 'San Marino'), ('Città di San Marino', 'Città di San Marino'),
                   ('Serravalle', 'Serravalle'), ('Dogana', 'Dogana'), ('Borgo Maggiore', 'Borgo Maggiore'),
                   ('Domagnano', 'Domagnano'), ('Fiorentino', 'Fiorentino'), ('Acquaviva', 'Acquaviva'),
                   ('Faetano', 'Faetano'), ('Montegiardino', 'Montegiardino'), ('Chiesanuova', 'Chiesanuova')],
        'districts': [('Serravalle, Dogana', 'Dogana', 'Serravalle'),
                      ('Serravalle, Falciano', 'Falciano', 'Serravalle')],
        'streets': [('Piazza della Libertà San Marino', 'Piazza della Libertà', 'Città di San Marino'),
                    ('Contrada del Collegio San Marino', 'Contrada del Collegio', 'Città di San Marino'),
                    ('Via Tre Settembre Dogana', 'Via Tre Settembre', 'Serravalle')],
        'addresses': [('Contrada del Collegio 1, San Marino', 'Contrada del Collegio', '1', 'Città di San Marino')],
        'levels': [(8, 9, 'castelli', 'UPECEDS', True)],
        'country': {'en': 'San Marino', 'pl': 'San Marino'},
    },

    'im': {
        'places': [('Douglas', 'Douglas'), ('Doolish', 'Douglas'), ('Ramsey', 'Ramsey'),
                   ('Rhumsaa', 'Ramsey'), ('Peel', 'Peel'), ('Purt ny h-Inshey', 'Peel'),
                   ('Castletown', 'Castletown'), ('Balley Chashtal', 'Castletown'),
                   ('Onchan', 'Onchan'), ('Port Erin', 'Port Erin'), ('Laxey', 'Laxey')],
        'streets': [('Strand Street Douglas', 'Strand Street', 'Douglas'),
                    ('Duke Street Douglas', 'Duke Street', 'Douglas'),
                    ('Loch Promenade Douglas', 'Loch Promenade', 'Douglas'),
                    ('Bucks Road Douglas', 'Bucks Road', 'Douglas'),
                    ('Athol Street Douglas', 'Athol Street', 'Douglas'),
                    ('Parliament Street Ramsey', 'Parliament Street', 'Ramsey')],
        'addresses': [('1 Bucks Road, Douglas', 'Bucks Road', '1', 'Douglas'),
                      ('Bucks Road 1, Douglas', 'Bucks Road', '1', 'Douglas')],
        'country': {'en': 'Isle of Man', 'pl': 'Wyspa Man'},
    },

    'is': {
        'places': [('Reykjavík', 'Reykjavík'), ('Reykjavik', 'Reykjavík'), ('Ísland', 'Ísland'),
                   ('Kópavogur', 'Kópavogur'), ('Hafnarfjörður', 'Hafnarfjörður'),
                   ('Akureyri', 'Akureyri'), ('Garðabær', 'Garðabær'), ('Selfoss', 'Selfoss'),
                   ('Ísafjörður', 'Ísafjörður'), ('Egilsstaðir', 'Egilsstaðir'), ('Höfn', 'Höfn')],
        'districts': [('Reykjavík, Vesturbær', 'Vesturbær', 'Reykjavíkurborg'),
                      ('Reykjavík, Breiðholt', 'Breiðholt', 'Reykjavíkurborg'),
                      ('Reykjavík, Grafarvogur', 'Grafarvogur', 'Reykjavíkurborg'),
                      ('Reykjavík, Hlíðar', 'Hlíðar', 'Reykjavíkurborg'),
                      ('Reykjavík, Laugardalur', 'Laugardalur', 'Reykjavíkurborg'),
                      ('Reykjavík, Miðborg', 'Miðborg', 'Reykjavíkurborg')],
        'streets': [('Laugavegur Reykjavík', 'Laugavegur', 'Reykjavíkurborg'),
                    ('Skólavörðustígur Reykjavík', 'Skólavörðustígur', 'Reykjavíkurborg'),
                    ('Austurstræti Reykjavík', 'Austurstræti', 'Reykjavíkurborg'),
                    ('Hverfisgata Reykjavík', 'Hverfisgata', 'Reykjavíkurborg'),
                    ('Hafnarstræti Akureyri', 'Hafnarstræti', 'Akureyrarbær')],
        'addresses': [('Laugavegur 1, Reykjavík', 'Laugavegur', '1', 'Reykjavíkurborg'),
                      ('Hallgrímstorg 1, Reykjavík', 'Hallgrímstorg', '1', 'Reykjavíkurborg'),
                      ('Austurbakki 2, Reykjavík', 'Austurbakki', '2', 'Reykjavíkurborg'),
                      ('Austurbakki 2, 101 Reykjavík', 'Austurbakki', '2', 'Reykjavíkurborg')],
        'levels': [(5, 8, 'regions', 'Hagstofa', True)],
        'country': {'en': 'Iceland', 'de': 'Island', 'pl': 'Islandia'},
    },

    'ie': {
        'places': [('Dublin', 'Dublin'), ('Baile Átha Cliath', 'Dublin'), ('Éire', 'Éire / Ireland'),
                   ('Cork', 'Cork'), ('Corcaigh', 'Cork'), ('Limerick', 'Limerick'),
                   ('Luimneach', 'Limerick'), ('Galway', 'Galway'), ('Gaillimh', 'Galway'),
                   ('Waterford', 'Waterford'), ('Port Láirge', 'Waterford'), ('Kilkenny', 'Kilkenny'),
                   ('Cill Chainnigh', 'Kilkenny'), ('Drogheda', 'Drogheda'), ('Dundalk', 'Dundalk')],
        'districts': [('Dublin, Rathmines', 'Rathmines', 'Dublin'),
                      ('Dublin, Ranelagh', 'Ranelagh', 'Dublin'),
                      ('Dublin, Drumcondra', 'Drumcondra', 'Dublin'),
                      ('Dublin, Phibsborough', 'Phibsborough', 'Dublin'),
                      ('Dublin, Ballsbridge', 'Ballsbridge', 'Dublin'),
                      ('Dublin, Clontarf', 'Clontarf', 'Dublin'),
                      ('Dublin, Temple Bar', 'Temple Bar', 'Dublin'),
                      ('Galway, Salthill', 'Salthill', 'Cathair na Gaillimhe')],
        'streets': [('Grafton Street Dublin', 'Grafton Street', 'Dublin'),
                    ('Dame Street Dublin', 'Dame Street', 'Dublin'),
                    ('Henry Street Dublin', 'Henry Street', 'Dublin'),
                    ('Grafton St Dublin', 'Grafton Street', 'Dublin'),
                    ('Shop Street Galway', 'Shop Street', 'Cathair na Gaillimhe'),
                    ('Sráid Grafton Baile Átha Cliath', 'Grafton Street', 'Dublin')],
        'addresses': [('1 Grafton Street, Dublin', 'Grafton Street', '1', 'Dublin'),
                      ('1 Grafton St, Dublin', 'Grafton Street', '1', 'Dublin'),
                      ('Grafton Street 1, Dublin', 'Grafton Street', '1', 'Dublin'),
                      ('1 Henry Street, Dublin', 'Henry Street', '1', 'Dublin'),
                      ('1 Shop Street, Galway', 'Shop Street', '1', 'Cathair na Gaillimhe')],
        'levels': [(5, 4, 'provinces', 'CSO', True), (6, 26, 'counties', 'CSO', True)],
        'country': {'en': 'Ireland', 'pl': 'Irlandia', 'de': 'Irland'},
    },

    'gb': {
        'places': [('London', 'London'), ('Birmingham', 'Birmingham'), ('Manchester', 'Manchester'),
                   ('Glasgow', 'Glasgow'), ('Glaschu', 'Glasgow'), ('Edinburgh', 'Edinburgh'),
                   ('Dùn Èideann', 'Edinburgh'), ('Cardiff', 'Cardiff'), ('Caerdydd', 'Cardiff'),
                   ('Swansea', 'Swansea'), ('Abertawe', 'Swansea'), ('Belfast', 'Belfast'),
                   ('Liverpool', 'Liverpool'), ('Leeds', 'Leeds'), ('Scotland', 'Alba / Scotland'),
                   ('Wales', 'Cymru / Wales'),
                   # GeoNames has Rhondda; the pack does not (2026-12-18)
                   ('Rhondda', 'Rhondda')],
        'districts': [('London, Camden', 'London Borough of Camden', 'Greater London'),
                      ('London, Soho', 'Soho', 'Greater London'),
                      ('London, Shoreditch', 'Shoreditch', 'Greater London'),
                      ('London, Brixton', 'Brixton', 'Greater London'),
                      ('London, Notting Hill', 'Notting Hill', 'Greater London'),
                      # GeoNames has both; the pack does not (2026-12-18)
                      ("London, Shepherd's Bush", "Shepherd's Bush", 'Greater London'),
                      ('London, South Croydon', 'South Croydon', 'Greater London'),
                      ('Manchester, Didsbury', 'Didsbury', 'Manchester'),
                      ('Birmingham, Edgbaston', 'Edgbaston', 'Birmingham'),
                      ('Glasgow, Partick', 'Partick', 'Glasgow City'),
                      ('Edinburgh, Leith', 'Leith', 'City of Edinburgh'),
                      ('Cardiff, Roath', 'Roath', 'Cardiff'),
                      ('Leeds, Headingley', 'Headingley', 'Leeds'),
                      ('Bristol, Clifton', 'Clifton', 'Bristol')],
        'streets': [('Oxford Street London', 'Oxford Street', 'London'),
                    ('Baker Street London', 'Baker Street', 'London'),
                    ('Downing Street London', 'Downing Street', 'London'),
                    ('Abbey Road London', 'Abbey Road', 'London'),
                    ('Abbey Rd London', 'Abbey Road', 'London'),
                    ('Princes Street Edinburgh', 'Princes Street', 'Edinburgh'),
                    ('Princes St Edinburgh', 'Princes Street', 'Edinburgh'),
                    ('Deansgate Manchester', 'Deansgate', 'Manchester'),
                    ('Mathew Street Liverpool', 'Mathew Street', 'Liverpool'),
                    ('Buchanan Street Glasgow', 'Buchanan Street', 'Glasgow'),
                    ('Queen Street Cardiff', 'Queen Street', 'Cardiff'),
                    ('Royal Avenue Belfast', 'Royal Avenue', 'Belfast')],
        'addresses': [('10 Downing Street, London', 'Downing Street', '10', 'London'),
                      ('10 Downing Street, London SW1A 2AA', 'Downing Street', '10', 'London'),
                      ('Downing Street 10, London', 'Downing Street', '10', 'London'),
                      ('3 Abbey Road, London', 'Abbey Road', '3', 'London')],
        'levels': [(4, 4, 'nations', 'ONS', True)],
        'country': {'en': 'United Kingdom', 'pl': 'Wielka Brytania', 'de': 'Vereinigtes Königreich'},
    },

    'nl': {
        'places': [('Amsterdam', 'Amsterdam'), ('Nederland', 'Nederland'), ('Rotterdam', 'Rotterdam'),
                   ('Den Haag', 'Den Haag'), ('The Hague', 'Den Haag'), ("'s-Gravenhage", 'Den Haag'),
                   ('Utrecht', 'Utrecht'), ('Eindhoven', 'Eindhoven'), ('Maastricht', 'Maastricht'),
                   ('Den Bosch', "'s-Hertogenbosch"), ("'s-Hertogenbosch", "'s-Hertogenbosch"),
                   ('Friesland', 'Fryslân'), ('Noord-Holland', 'Noord-Holland')],
        'districts': [('Amsterdam, Jordaan', 'Jordaan', 'Amsterdam'),
                      ('Amsterdam, De Pijp', 'De Pijp', 'Amsterdam'),
                      ('Amsterdam, Bijlmer', 'Bijlmer', 'Amsterdam'),
                      ('Amsterdam, IJburg', 'IJburg', 'Amsterdam'),
                      ('Amsterdam, Zuidas', 'Zuidas', 'Amsterdam'),
                      ('Rotterdam, Kralingen', 'Kralingen', 'Rotterdam'),
                      ('Rotterdam, Delfshaven', 'Delfshaven', 'Rotterdam'),
                      ('Den Haag, Scheveningen', 'Scheveningen', 'Den Haag'),
                      ('Utrecht, Lombok', 'Lombok', 'Utrecht'),
                      ('Eindhoven, Strijp', 'Strijp', 'Eindhoven')],
        'streets': [('Damrak Amsterdam', 'Damrak', 'Amsterdam'),
                    ('Kalverstraat Amsterdam', 'Kalverstraat', 'Amsterdam'),
                    ('Prinsengracht Amsterdam', 'Prinsengracht', 'Amsterdam'),
                    ('Herengracht Amsterdam', 'Herengracht', 'Amsterdam'),
                    ('Eerste Constantijn Huygensstraat Amsterdam', 'Eerste Constantijn Huygensstraat', 'Amsterdam'),
                    ('1e Constantijn Huygensstraat Amsterdam', 'Eerste Constantijn Huygensstraat', 'Amsterdam'),
                    ('Coolsingel Rotterdam', 'Coolsingel', 'Rotterdam'),
                    ('Lange Voorhout Den Haag', 'Lange Voorhout', 'Den Haag'),
                    ('Oudegracht Utrecht', 'Oudegracht', 'Utrecht')],
        'addresses': [('Prinsengracht 263, Amsterdam', 'Prinsengracht', '263', 'Amsterdam'),
                      ('Museumstraat 1, Amsterdam', 'Museumstraat', '1', 'Amsterdam'),
                      ('Museumstraat 1, 1071 XX Amsterdam', 'Museumstraat', '1', 'Amsterdam'),
                      ('Museumstraat 1, 1071XX Amsterdam', 'Museumstraat', '1', 'Amsterdam'),
                      ('Nieuwezijds Voorburgwal 147, Amsterdam', 'Nieuwezijds Voorburgwal', '147', 'Amsterdam'),
                      ('Coolsingel 40, Rotterdam', 'Coolsingel', '40', 'Rotterdam')],
        'levels': [(4, 12, 'provinces', 'CBS', True), (8, 342, 'gemeenten', 'CBS 2025', False)],
        'country': {'en': 'Netherlands', 'pl': 'Holandia', 'de': 'Niederlande'},
    },

    'be': {
        'places': [('Bruxelles', 'Bruxelles - Brussel'), ('Brussel', 'Bruxelles - Brussel'),
                   ('Brussels', 'Bruxelles - Brussel'), ('Antwerpen', 'Antwerpen'),
                   ('Anvers', 'Antwerpen'), ('Antwerp', 'Antwerpen'), ('Gent', 'Gent'),
                   ('Gand', 'Gent'), ('Ghent', 'Gent'), ('Liège', 'Liège'), ('Luik', 'Liège'),
                   ('Lüttich', 'Liège'), ('Charleroi', 'Charleroi'), ('Bergen', 'Mons'),
                   ('Namen', 'Namur'), ('Louvain', 'Leuven'), ('Bruges', 'Brugge'),
                   ('Malines', 'Mechelen'), ('Courtrai', 'Kortrijk'), ('Ixelles', 'Ixelles - Elsene'),
                   ('Elsene', 'Ixelles - Elsene')],
        'districts': [('Bruxelles, Laeken', 'Laeken - Laken', 'Bruxelles - Brussel'),
                      ('Brussel, Laken', 'Laeken - Laken', 'Bruxelles - Brussel'),
                      ('Antwerpen, Berchem', 'Berchem', 'Antwerpen'),
                      ('Antwerpen, Borgerhout', 'Borgerhout', 'Antwerpen'),
                      ('Antwerpen, Deurne', 'Deurne', 'Antwerpen'),
                      ('Antwerpen, Eilandje', 'Eilandje', 'Antwerpen'),
                      ('Gent, Ledeberg', 'Ledeberg', 'Gent'),
                      ('Gent, Sint-Amandsberg', 'Sint-Amandsberg', 'Gent')],
        'streets': [('Rue Neuve Bruxelles', 'Rue Neuve - Nieuwstraat', 'Bruxelles - Brussel'),
                    ('Nieuwstraat Brussel', 'Rue Neuve - Nieuwstraat', 'Bruxelles - Brussel'),
                    ('Rue de la Loi Bruxelles', 'Rue de la Loi - Wetstraat', 'Bruxelles - Brussel'),
                    ('Wetstraat Brussel', 'Rue de la Loi - Wetstraat', 'Bruxelles - Brussel'),
                    ('Meir Antwerpen', 'Meir', 'Antwerpen'),
                    ('Korenmarkt Gent', 'Korenmarkt', 'Gent'),
                    ('Steenstraat Brugge', 'Steenstraat', 'Brugge')],
        'addresses': [('Rue de la Loi 16, Bruxelles', 'Rue de la Loi - Wetstraat', '16', 'Bruxelles - Brussel'),
                      ('Wetstraat 16, Brussel', 'Rue de la Loi - Wetstraat', '16', 'Bruxelles - Brussel'),
                      ('16 Rue de la Loi, 1000 Bruxelles', 'Rue de la Loi - Wetstraat', '16', 'Bruxelles - Brussel'),
                      ('Grand-Place 1, Bruxelles', 'Grand-Place - Grote Markt', '1', 'Bruxelles - Brussel'),
                      ('Grote Markt 1, Brussel', 'Grand-Place - Grote Markt', '1', 'Bruxelles - Brussel'),
                      ('Rue Neuve 1, Bruxelles', 'Rue Neuve - Nieuwstraat', '1', 'Bruxelles - Brussel'),
                      ('Meir 50, Antwerpen', 'Meir', '50', 'Antwerpen'),
                      ('Korenmarkt 16, Gent', 'Korenmarkt', '16', 'Gent')],
        'levels': [(4, 3, 'regions', 'Statbel', True), (6, 10, 'provinces', 'Statbel', True),
                   (8, 565, 'communes', 'Statbel 2025', True)],
        'country': {'en': 'Belgium', 'pl': 'Belgia', 'de': 'Belgien'},
    },

    'dk': {
        'places': [('København', 'København'), ('Copenhagen', 'København'),
                   ('Koebenhavn', 'København'), ('Danmark', 'Danmark'),
                   # the cities are only their municipalities in dk-2026-12-07: "Aarhus Kommune"
                   ('Aarhus', 'Aarhus'), ('Århus', 'Aarhus'), ('Odense', 'Odense'),
                   ('Aalborg', 'Aalborg'), ('Esbjerg', 'Esbjerg'), ('Frederiksberg', 'Frederiksberg'),
                   ('Helsingør', 'Helsingør'), ('Elsinore', 'Helsingør'), ('Roskilde', 'Roskilde')],
        'districts': [('København, Nørrebro', 'Nørrebro', 'Københavns Kommune'),
                      ('København, Vesterbro', 'Vesterbro', 'Københavns Kommune'),
                      ('København, Østerbro', 'Østerbro', 'Københavns Kommune'),
                      ('København, Christianshavn', 'Christianshavn', 'Københavns Kommune'),
                      ('København, Valby', 'Valby', 'Københavns Kommune'),
                      ('Koebenhavn, Noerrebro', 'Nørrebro', 'Københavns Kommune')],
        'streets': [('Nyhavn København', 'Nyhavn', 'København'),
                    ('Østergade København', 'Østergade', 'København'),
                    ('Vesterbrogade København', 'Vesterbrogade', 'København'),
                    ('Nørrebrogade København', 'Nørrebrogade', 'København'),
                    ('H.C. Andersens Boulevard København', 'H.C. Andersens Boulevard', 'København'),
                    ('Søndergade Aarhus', 'Søndergade', 'Aarhus Kommune'),
                    ('Vestergade Odense', 'Vestergade', 'Odense Kommune')],
        'addresses': [('Prins Jørgens Gård 1, København', 'Prins Jørgens Gård', '1', 'København'),
                      ('Rådhuspladsen 1, København', 'Rådhuspladsen', '1', 'København'),
                      ('Vesterbrogade 3, København', 'Vesterbrogade', '3', 'København'),
                      ('Vesterbrogade 3, 1630 København V', 'Vesterbrogade', '3', 'København')],
        'levels': [(4, 5, 'regions', 'Danmarks Statistik', True),
                   (7, 98, 'kommuner', 'Danmarks Statistik', True)],
        'country': {'en': 'Denmark', 'pl': 'Dania', 'de': 'Dänemark'},
    },

    'no': {
        'places': [('Oslo', 'Oslo'), ('Norge', 'Norge'), ('Noreg', 'Norge'), ('Bergen', 'Bergen'),
                   ('Trondheim', 'Trondheim'), ('Stavanger', 'Stavanger'), ('Drammen', 'Drammen'),
                   ('Kristiansand', 'Kristiansand'), ('Tromsø', 'Tromsø'), ('Tromsoe', 'Tromsø'),
                   ('Romsa', 'Tromsø')],
        'districts': [('Oslo, Grünerløkka', 'Grünerløkka', 'Oslo'),
                      ('Oslo, Frogner', 'Frogner', 'Oslo'),
                      ('Oslo, Majorstuen', 'Majorstuen', 'Oslo'),
                      ('Oslo, Sagene', 'Sagene', 'Oslo'),
                      ('Oslo, Gamle Oslo', 'Gamle Oslo', 'Oslo'),
                      ('Oslo, Grønland', 'Grønland', 'Oslo'),
                      ('Bergen, Årstad', 'Årstad', 'Bergen'),
                      ('Bergen, Fana', 'Fana', 'Bergen'),
                      ('Trondheim, Bakklandet', 'Bakklandet', 'Trondheim')],
        'streets': [('Karl Johans gate Oslo', 'Karl Johans gate', 'Oslo'),
                    ('Karl Johans gt. Oslo', 'Karl Johans gate', 'Oslo'),
                    ('Karl Johansgate Oslo', 'Karl Johans gate', 'Oslo'),
                    ('Bogstadveien Oslo', 'Bogstadveien', 'Oslo'),
                    ('Bogstadvn. Oslo', 'Bogstadveien', 'Oslo'),
                    ('Thorvald Meyers gate Oslo', 'Thorvald Meyers gate', 'Oslo'),
                    ('Torgallmenningen Bergen', 'Torgallmenningen', 'Bergen'),
                    ('Munkegata Trondheim', 'Munkegata', 'Trondheim')],
        'addresses': [('Karl Johans gate 22, Oslo', 'Karl Johans gate', '22', 'Oslo'),
                      ('Karl Johans gt. 22, Oslo', 'Karl Johans gate', '22', 'Oslo'),
                      ('Karl Johans gate 22, 0026 Oslo', 'Karl Johans gate', '22', 'Oslo'),
                      ('Slottsplassen 1, Oslo', 'Slottsplassen', '1', 'Oslo'),
                      ('Stortorvet 7, Oslo', 'Stortorvet', '7', 'Oslo'),
                      ('Bogstadveien 1, Oslo', 'Bogstadveien', '1', 'Oslo'),
                      ('Bogstadvn. 1, Oslo', 'Bogstadveien', '1', 'Oslo')],
        'levels': [(4, 15, 'fylker', 'SSB 2024', False), (7, 357, 'kommuner', 'SSB 2024', False)],
        'country': {'en': 'Norway', 'pl': 'Norwegia', 'de': 'Norwegen'},
    },

    'se': {
        'places': [('Stockholm', 'Stockholm'), ('Sverige', 'Sverige'), ('Göteborg', 'Göteborg'),
                   ('Gothenburg', 'Göteborg'),
                   # the cities are only their municipalities in se-2026-12-04: "Malmö kommun";
                   # the only Uppsala a hamlet in Östergötland
                   ('Malmö', 'Malmö', 'Skåne län'), ('Uppsala', 'Uppsala', 'Uppsala län'),
                   ('Västerås', 'Västerås', 'Västmanlands län'), ('Örebro', 'Örebro', 'Örebro län'), ('Linköping', 'Linköping'), ('Helsingborg', 'Helsingborg'),
                   ('Skåne', 'Skåne län')],
        'districts': [('Stockholm, Södermalm', 'Södermalm', 'Stockholms kommun'),
                      ('Stockholm, Östermalm', 'Östermalm', 'Stockholms kommun'),
                      ('Stockholm, Kungsholmen', 'Kungsholmen', 'Stockholms kommun'),
                      ('Stockholm, Djurgården', 'Djurgården', 'Stockholms kommun'),
                      ('Stockholm, Gamla stan', 'Gamla stan', 'Stockholms kommun'),
                      ('Göteborg, Majorna', 'Majorna', 'Göteborgs Stad'),
                      ('Göteborg, Haga', 'Haga', 'Göteborgs Stad'),
                      ('Malmö, Möllevången', 'Möllevången', 'Malmö kommun')],
        'streets': [('Drottninggatan Stockholm', 'Drottninggatan', 'Stockholm'),
                    ('Götgatan Stockholm', 'Götgatan', 'Stockholm'),
                    ('Strandvägen Stockholm', 'Strandvägen', 'Stockholm'),
                    ('Västerlånggatan Stockholm', 'Västerlånggatan', 'Stockholm'),
                    ('Kungsportsavenyen Göteborg', 'Kungsportsavenyen', 'Göteborg'),
                    ('Södergatan Malmö', 'Södergatan', 'Malmö kommun'),
                    ('Svartbäcksgatan Uppsala', 'Svartbäcksgatan', 'Uppsala kommun')],
        'addresses': [('Riksgatan 1, Stockholm', 'Riksgatan', '1', 'Stockholm'),
                      ('Hantverkargatan 1, Stockholm', 'Hantverkargatan', '1', 'Stockholm'),
                      ('Hantverkargatan 1, 111 52 Stockholm', 'Hantverkargatan', '1', 'Stockholm'),
                      ('Slottsbacken 1, Stockholm', 'Slottsbacken', '1', 'Stockholm')],
        'levels': [(4, 21, 'län', 'SCB', True), (7, 290, 'kommuner', 'SCB', True)],
        'country': {'en': 'Sweden', 'pl': 'Szwecja', 'de': 'Schweden'},
    },

    'fi': {
        'places': [('Helsinki', 'Helsinki'), ('Helsingfors', 'Helsinki'), ('Suomi', 'Suomi / Finland'),
                   ('Espoo', 'Espoo'), ('Esbo', 'Espoo'), ('Tampere', 'Tampere'),
                   ('Tammerfors', 'Tampere'), ('Vantaa', 'Vantaa'), ('Vanda', 'Vantaa'),
                   ('Oulu', 'Oulu'), ('Uleåborg', 'Oulu'), ('Turku', 'Turku'), ('Åbo', 'Turku'),
                   ('Vaasa', 'Vaasa'), ('Vasa', 'Vaasa')],
        'districts': [('Helsinki, Kallio', 'Kallio', 'Helsinki'),
                      ('Helsingfors, Berghäll', 'Kallio', 'Helsinki'),
                      ('Helsinki, Kamppi', 'Kamppi', 'Helsinki'),
                      ('Helsinki, Punavuori', 'Punavuori', 'Helsinki'),
                      ('Helsinki, Töölö', 'Töölö', 'Helsinki'),
                      ('Helsinki, Kruununhaka', 'Kruununhaka', 'Helsinki'),
                      ('Tampere, Pispala', 'Pispala', 'Tampere')],
        'streets': [('Mannerheimintie Helsinki', 'Mannerheimintie', 'Helsinki'),
                    ('Mannerheimvägen Helsingfors', 'Mannerheimintie', 'Helsinki'),
                    ('Aleksanterinkatu Helsinki', 'Aleksanterinkatu', 'Helsinki'),
                    ('Alexandersgatan Helsingfors', 'Aleksanterinkatu', 'Helsinki'),
                    ('Pohjoisesplanadi Helsinki', 'Pohjoisesplanadi', 'Helsinki'),
                    ('Hämeenkatu Tampere', 'Hämeenkatu', 'Tampere'),
                    ('Aurakatu Turku', 'Aurakatu', 'Turku')],
        'addresses': [('Mannerheimintie 30, Helsinki', 'Mannerheimintie', '30', 'Helsinki'),
                      ('Mannerheimintie 30, 00100 Helsinki', 'Mannerheimintie', '30', 'Helsinki'),
                      ('Mannerheimvägen 30, Helsingfors', 'Mannerheimintie', '30', 'Helsinki'),
                      ('Kaivokatu 1, Helsinki', 'Kaivokatu', '1', 'Helsinki')],
        'levels': [(4, 19, 'maakunnat', 'Tilastokeskus', True), (8, 308, 'kunnat', 'Tilastokeskus', True)],
        'country': {'en': 'Finland', 'pl': 'Finlandia', 'de': 'Finnland'},
    },
}


# -- habits ---------------------------------------------------------------------
#
# How people there write an address the API was sampled for: each a label and
# what it makes of (street, number, postcode, city), nothing (None or False)
# where it does not apply. The address sampled is the one to find.

def _ending(pairs):
    """A street's last word shortened, as it is written: Hauptstraße, Hauptstr."""
    def shorten(street):
        for long, short in pairs:
            if street.endswith(long):
                return street[:-len(long)] + short
        return None
    return shorten


def _letters(pairs):
    """The letters a keyboard without them is typed with: München, Muenchen."""
    def spell(text):
        for letter, typed in pairs:
            text = text.replace(letter, typed).replace(letter.upper(), typed.capitalize())
        return text
    return spell


_str = _ending([('straße', 'str.'), ('Straße', 'Str.'), ('strasse', 'str.'), ('Strasse', 'Str.')])
_eszett = _ending([('strasse', 'straße'), ('Strasse', 'Straße')])
_gate = _ending([(' gate', ' gt.'), ('gata', 'gt.'), ('veien', 'vn.'), ('vegen', 'vn.')])
_english = _ending([(' Road', ' Rd'), (' Street', ' St'), (' Avenue', ' Ave')])
_umlauts = _letters([('ä', 'ae'), ('ö', 'oe'), ('ü', 'ue'), ('ß', 'ss')])
_nordic = _letters([('ø', 'oe'), ('å', 'aa'), ('æ', 'ae')])
_ORDINALS = {'Eerste': '1e', 'Tweede': '2e', 'Derde': '3e', 'Vierde': '4e', 'Vijfde': '5e'}


def _changed(make, *parts):
    """``make``'s query, or None when nothing in it changed."""
    new = [make(p) if p else p for p in parts]
    return None if new == list(parts) or None in new else new


def _postcode(s, n, p, c):
    return p and '{} {}, {} {}'.format(s, n, p, c)


def _number_first(s, n, p, c):
    return '{} {}, {}'.format(n, s, c)


def _short(shorten):
    def habit(s, n, p, c):
        short = shorten(s)
        return short and '{} {}, {}'.format(short, n, c)
    return habit


def _spelt(spell):
    def habit(s, n, p, c):
        new = _changed(spell, s, c)
        return new and '{} {}, {}'.format(new[0], n, new[1])
    return habit


POSTCODE = ('street number, postcode city', _postcode)
NUMBER_FIRST = ('number street, city', _number_first)
STR = ('Str. for Straße', _short(_str))
UMLAUTS = ('ae oe ue ss for ä ö ü ß', _spelt(_umlauts))
NORDIC = ('oe aa ae for ø å æ', _spelt(_nordic))
GERMAN = [POSTCODE, STR, UMLAUTS]
ENGLISH = [NUMBER_FIRST,
           ('number street, city postcode', lambda s, n, p, c: p and '{} {}, {} {}'.format(n, s, c, p)),
           ('Rd St Ave', lambda s, n, p, c: _english(s) and '{} {}, {}'.format(n, _english(s), c))]


def _two_names(which):
    """Brussels writes both names, "Rue Neuve - Nieuwstraat"; a person types one."""
    def habit(s, n, p, c):
        if ' - ' not in s:
            return None
        street, city = s.split(' - ')[which], c.split(' - ')[which] if ' - ' in c else c
        return '{} {}, {}'.format(street, n, city)
    return habit


def _dutch_ordinal(s, n, p, c):
    first, _, rest = s.partition(' ')
    return first in _ORDINALS and rest and '{} {} {}, {}'.format(_ORDINALS[first], rest, n, c)


HABITS = {
    'pl': [('ul. street number, city', lambda s, n, p, c: 'ul. {} {}, {}'.format(s, n, c)),
           POSTCODE,
           ('flat number: street number/3, city',
            lambda s, n, p, c: re.fullmatch(r'\d+[a-zA-Z]?', n) and '{} {}/3, {}'.format(s, n, c)),
           ('flat number: street number m. 3, city',
            lambda s, n, p, c: re.fullmatch(r'\d+[a-zA-Z]?', n) and '{} {} m. 3, {}'.format(s, n, c))],
    'de': GERMAN,
    'at': GERMAN,
    'ch': GERMAN + [('ß for ss', _short(_eszett))],
    'li': GERMAN + [('ß for ss', _short(_eszett))],
    'lu': [POSTCODE, NUMBER_FIRST,
           ('number street, L-postcode city', lambda s, n, p, c: p and '{} {}, L-{} {}'.format(n, s, p, c))],
    'mc': [POSTCODE, NUMBER_FIRST],
    'sm': [POSTCODE],
    'nl': [POSTCODE,
           ('postcode without its space',
            lambda s, n, p, c: p and ' ' in p and '{} {}, {} {}'.format(s, n, p.replace(' ', ''), c)),
           ('1e for Eerste', _dutch_ordinal),
           ('letter apart: 12 A',
            lambda s, n, p, c: re.fullmatch(r'\d+[A-Za-z]', n) and '{} {} {}, {}'.format(s, n[:-1], n[-1], c))],
    'be': [POSTCODE, ('the first of two names', _two_names(0)), ('the second of two names', _two_names(1))],
    'gb': ENGLISH,
    'ie': ENGLISH,
    'im': ENGLISH,
    'dk': [POSTCODE, NORDIC,
           ('floor and side: 2. th.', lambda s, n, p, c: '{} {}, 2. th., {}'.format(s, n, c))],
    'no': [POSTCODE, NORDIC, ('gt. for gate, vn. for veien', _short(_gate))],
    'se': [POSTCODE, ('flat: lgh 1101', lambda s, n, p, c: '{} {} lgh 1101, {}'.format(s, n, c))],
    'fi': [POSTCODE, ('stairway and flat: A 5',
                      lambda s, n, p, c: re.fullmatch(r'\d+', n) and '{} {} A 5, {}'.format(s, n, c))],
    'is': [POSTCODE],
}
