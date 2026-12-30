# The REST API

Everything here is read from OpenSearch: the index carries the geometry as
well as the searchable fields, so a request never queries PostGIS, and a
cluster loaded with [published packs](packs.md) answers it as well as one
built from a database.

## Wiring it in

The API needs the `api` extra, Django REST framework in `INSTALLED_APPS`, and
a populated index (see the [README](../README.md#installation)):

```python
from django_osm_locations.api.urls import urlpatterns as locations_urls

urlpatterns = [path("api/", include(locations_urls))]
```

```python
LOCATIONS_OPENSEARCH_HOSTS = ["http://opensearch:9200"]
```

Every setting the API reads is in the [reference](reference.md#settings).

## Endpoints

| Endpoint | Purpose |
|---|---|
| `GET /api/search/` | search across every location type |
| `GET /api/countries/`, `/api/places/`, `/api/streets/`, … | the same, restricted to one type |
| `GET /api/<type>/<slug>/` | one location, with full geometry |
| `GET /api/reverse/?point=lon,lat` | what is at a point: the nearest address, or street, or place (see [Reverse geocoding](#reverse-geocoding)) |

Types are `countries`, `country-subareas`, `places`, `place-subareas`,
`streets`, `addresses`. There is one list endpoint for each of them.

## Parameters

### Search and lists

`/api/search/` and the six list endpoints take the same parameters; on a list
endpoint the type is fixed and `type` is not read.

| Parameter | Default | Meaning |
|---|---|---|
| `q` | none | the text searched, in names and ancestry; every word has to be found (see [How a search is answered](#how-a-search-is-answered)) |
| `type` | every type | `?type=places,streets`: the types to search, comma-separated (search endpoint) |
| `exclude_type` | none | `?exclude_type=addresses`: types to leave out, comma-separated; an error when it leaves nothing |
| `within` | none | `?within=douglas`: only inside that ancestor slug. Comma-separated, and then every one has to be an ancestor. `places:antwerpen` names an ancestor of that type alone; the type is one of `countries`, `country-subareas`, `places`, `place-subareas`, `streets` |
| `bbox` | none | `?bbox=-5,54,-4,55`: `minlon,minlat,maxlon,maxlat`; the result's centre is inside it |
| `near` + `radius` | `radius=10km` | `?near=-4.4,54.1&radius=5km`: the result's centre within that distance of the point (`lon,lat`). `radius` is an OpenSearch distance, `500m` or `5km`, with no upper limit |
| `prefer` | none | `?prefer=19.94,50.06`: rank what is nearer this point (`lon,lat`) higher; nothing is left out. Read only with `q` |
| `admin_level` | none | `?admin_level=4,6`: only these OSM admin levels |
| `postcode` | none | `?postcode=31-019`: only what carries that postcode, comma-separated for any of several — a house as its own, a street, a place or a district as one of its houses' (see [Postcodes](#postcodes)) |
| `order` | `relevance` with `q`; without it `size`, or `number` for a request that is only addresses | `relevance`, `name`, `size` (largest area, then longest street) or `number` (house numbers in walking order); any other value sorts by size |
| `fields` | every field | `?fields=suggest`, or a list such as `name,slug,center` |
| `geometry` | `false` | `true` (or `1`, `yes`): include the full geometry in list results |
| `lang` | none | names in that language where OSM has one, ancestry included; in Latin letters where it has none and the language is written so (see [Languages](#languages)) |
| `page` | `1` | a positive integer |
| `page_size` | `20` | a positive integer; more than 200 is answered with 200 |

A page has to end within the first 10,000 results: the indexes keep
OpenSearch's default `max_result_window`, and a page past it is a 400 that
says to narrow the search.

`lang` does a second thing. A street's word that `q` may carry and a name may
not -- "ulica" in Polish and Croatian -- is skipped, and the language says
which. Without `lang` the languages of the `Accept-Language` header choose
it (the response says `Vary: Accept-Language`), and without either the words
of every language are skipped. "ul." is skipped in any language. The header
does not translate anything; only `lang` does.

### Detail

`/api/<type>/<slug>/` takes `within`, as above, to choose between locations
that share a slug, and `lang`. It always answers with the geometry.

### Reverse

`/api/reverse/` takes `point` (required, `lon,lat`), `radius` (`100m` when not
given, at most `1km`; `50m`, `0.5km` or a bare number of metres) and `fields`,
`geometry` and `lang` as search does. See [Reverse geocoding](#reverse-geocoding).

## Responses

```json
{
  "total": 42,
  "page": 1,
  "page_size": 20,
  "results": [
    {
      "type": "places",
      "name": "Douglas",
      "slug": "douglas",
      "score": 8.4,
      "center": {"lon": -4.48, "lat": 54.15},
      "bbox": [-4.5, 54.1, -4.4, 54.2],
      "area": 0.0031,
      "population": 26218,
      "osm": {"node_id": null, "way_id": null, "relation_id": 1234},
      "ancestry": [{"level": "country", "slug": "isle-of-man", "name": "Isle of Man"}],
      "ancestry_slugs": ["isle-of-man"],
      "path": ["Isle of Man", "Douglas"]
    }
  ]
}
```

The example is abridged, and its values are made up. `total` is exact, and a
search that ran out of time adds `"timed_out": true` (see
[Relevance](#relevance)).

### What the example leaves out

Every result also has:

| Field | What it is |
|---|---|
| `names` | OSM's translations of the name, by language, and `und-Latn`, the name in Latin letters where it is written in another script |
| `names_all` | every translation once, as a list |
| `former_slugs` | slugs earlier packs gave the location (see [Slugs](data-model.md#slugs-that-move-between-packs)) |
| `admin_level` | the OSM `admin_level` it came from; null for what no boundary made, such as a place node or a street |
| `ancestry_names` | the ancestors' names, as a list |
| `ancestry_latin` | the ancestors' names in Latin letters, where they are written in another script |
| `place_names` | the names of the places among the ancestors |
| `osm.merged_node_ids`, `merged_way_ids`, `merged_relation_ids` | the OSM ids of the rows merged into this one, where there are any |
| `osm.merged_registry_ids` | an address's: the register's ids of its houses merged into this one, where there are any (`PRG:<id>`) |

and by type:

| Type | Fields |
|---|---|
| countries, country-subareas, places, place-subareas | `area` (km², land only once clipped), `population`, `seat` and `seat_name` (where the administration sits) |
| places | `twin_of`: the district a place drawn as a point is the twin of |
| place-subareas, streets, addresses | `place_population`: the population of the place it is in, which it ranks by |
| streets | `length`, `postal_names`: the post towns its houses name that its ancestry does not have |
| places, place-subareas, streets | `postcodes`: the postcodes its houses carry, the most carried first, on the detail endpoint and where `fields` asks for it; lists leave it out, as a city has thousands (see [Postcodes](#postcodes)) |
| addresses | `house_number`, `house_number_sort`, `street_name`, `settlement_name`, `postcode`, `postal_names`, `shared_slug` (the slug the house shared with others, where it did), `registry` (the register that added it where OSM has none, `PRG`, `RYHTI`) and `registry_id` (its id there, `PRG:<id>`, `RYHTI:<id>`; see [Addresses from a country's register](data-model.md#addresses-from-a-countrys-register)) |

`geometry` comes with `?geometry=true` and on the detail endpoint. A country
border per hit is a lot of JSON, which is why lists leave it out.

There is no numeric `id`: each country is built in a database of its own, so
row ids repeat between countries and would mean nothing outside one. A
location is identified by its `type`, its country and its `slug` — for the
United States, built a state at a time, its state (see [Slugs](#slugs)).

`path` is the ancestry and the location's own name ready to print, in the
requested `lang`. It collapses a name repeated by the next level: a city with
county rights is a county, a commune and a place all called Żory, three levels
in `ancestry` — each with its own slug, which is what `within=` filters on —
and once in `path`.

`fields=suggest` answers with `type`, `slug`, `name`, `path`, `country`,
`center`, `bbox` and `score`, without the ancestry three times over, the
translations and the OSM ids (sizes in
[Measurements](development.md#api)). `country` is the slug of the country the
result is in, which with the type and slug names it — except in the United
States, built a state at a time, where two states can share a slug (see
[Slugs](#slugs)): there ask for the fields by name, `suggest` cannot be
mixed with others, with `ancestry_slugs` among them —
`fields=type,slug,name,path,country,center,bbox,score,ancestry_slugs` — and
the state's slug in it is what tells them apart. Any other list of fields
can be asked for by name; a field a result does not have comes back as null.

## Errors

| Status | When |
|---|---|
| 400 `{"detail": "..."}` | a parameter that cannot be read: an unknown type, `exclude_type` leaving nothing, a malformed `bbox`, `near`, `prefer` or `point`, a `prefer` or `point` out of range, `fields=suggest` mixed with names, a `page` or `page_size` that is not a positive integer, a page past the 10,000th result, `within` with an unknown type, an `admin_level` that is not numbers, a reverse `radius` that is not a distance, not above 0 or above 1 km |
| 404 `{"detail": "..."}` | the detail endpoint: an unknown type, or no location of that slug |
| 409 `{"detail": "...", "candidates": [...]}` | the detail endpoint: more than one location has the slug (see [Slugs](#slugs)) |
| 500 | OpenSearch unreachable |
| 503 `{"detail": "..."}` | the reverse endpoint: a search rejected or out of time, or a box round the point too full to read (see [Reverse geocoding](#reverse-geocoding)) |

A search that runs out of time is not an error: it answers 200 with what it
found and `"timed_out": true`. A reverse look-up that does is a 503, as what
it did not reach may have been the answer.

## How a search is answered

Names match as prefixes: an edge n-gram analyser at index time, with
`asciifolding`, so `munch` and `münch` both find *München*, and `krak` finds
Kraków. Every word of `q` has to be found, in the name or in the ancestry.
When that finds nothing, the search is asked again in other ways, each only
when the one before found too little:

A postcode alone is asked for as a postcode first (see
[Postcodes](#postcodes)); the stages below are for a name, and for a postcode
nothing carries.

```mermaid
flowchart TD
    A["q, the types and the filters"] --> B["Strict: every word found"]
    B --> C{"No hits, and Osiedle, Aleja or Plac typed?"}
    C -->|yes| D["Relaxed: those words optional"]
    C -->|no| E
    D --> E{"Still no hits?"}
    E -->|yes| F["Folded: ae, oe, ue and aa read as one letter"]
    E -->|no| G
    F --> G{"20 hits or fewer, and the best lacks a word whole?"}
    G -->|yes| H["Typo: a word may be misspelt, kept if it finds more"]
    G -->|no| I
    H --> I{"No hits, on page 1?"}
    I -->|yes| J["Loose: any word"]
    I -->|no| K
    J --> K["Language, path and fields applied"]
```

- **Strict.** What is typed around an address and is no word of a name is
  read for what it is first (see [Addresses](#addresses)), and the rest is
  required. When more than one index is searched, the search gathers term
  statistics across them first (`dfs_query_then_fetch`): each index scores
  over its own documents, and a score from the places index is not
  comparable with one from the much larger streets index.
- **Relaxed.** `Aleja`, `Osiedle` and `Plac`, and `al.`, `os.` and `pl.`,
  are required only while something has them, since a name leaves them out
  as often as it carries them.
- **Folded.** Letters typed as two where a keyboard has no key for them: ae,
  oe and ue for ä, ö and ü, oe and aa for ø and å. "Aeulestrasse" finds
  Äulestrasse, "Laesoe" Læsø. Only when nothing has the words as typed, since
  in Dutch, French or Finnish the same pairs are letters of their own:
  Groen, Coeur, Aalto. Up to eight forms are asked in one request, and the
  first whose best hit has the words whole is the answer.
- **Typo.** A misspelt name is found too: `Warszwa` is Warszawa, and
  `Marszałkowska Warszwa` the street there. Asked only when few results (20
  or fewer) have every word as typed and the best of them has one only as the
  start of another word — `Szczecn` is the start of the village Szczecno, and
  finds Szczecin beside it. A word may be one letter off, two from six
  letters up, and its first letter is taken as typed. What the strict stage
  found is found here too, the misspelt matches among it at half their
  score, and the answer is kept only when it has more. Addresses are not
  found misspelt: the street is. Not asked of a request for addresses alone.
- **Loose.** When nothing has every word — a typo, or a word the data does
  not know — the answer is what has any of them. Only on the first page.

With one or two letters and no digit, addresses are left out of a search
across types: `Ma` was the start of some 400,000 house names in Poland and
Germany (November 2026), and nobody means one yet. A request for addresses alone is answered
anyway.

A place drawn as a point inside the district of its name is that district
mapped twice; a search leaves the place out and the district answers for
both.

Each request to OpenSearch is given two seconds
(`LOCATIONS_SEARCH_TIMEOUT`, `None` for no limit); one that runs out answers
with what it found and `"timed_out": true`. One search can make several such
requests, a stage each.

## Relevance

A text score alone does not know what kind of thing it matched or how big it
is, which on a country's worth of data puts the three districts named Warszawa
above the city of 1.8 million, and ties Kraków with the village of
Krakuszowice. Multiplicative factors fix that; being multiplied rather than
added, they hold for a strong text match and a weak one alike.

- **type** — each type has a weight:

  | Type | Weight |
  |---|---|
  | `countries` | 8 |
  | `country-subareas` | 5 |
  | `places` | 4 |
  | `place-subareas` | 2 |
  | `streets` | 1 |
  | `addresses` | 0.5 |

  Divisions rank above the settlements inside them, so that searching a
  region's name reaches the region: "ireland" offers Northern Ireland before
  Belfast, and "yorkshire" the county before any town in it. A division
  whose whole name, or a translation of it, is the whole query is halved, to
  2.5: below a place, still above a district. Poland has both a city and a
  county called Gdańsk, and "Gdańsk" is the city; "Kent" is still the county,
  its size telling against a hamlet's. Addresses rank below streets, so that
  looking for a street name does not bury it under every house on it.
  `LOCATIONS_TYPE_BOOSTS` replaces the table; a type left out of it weighs 1.
- **size** — population where OSM provides it, or Wikidata where OSM does
  not (see [Population](data-model.md#population)), area otherwise, damped
  by a logarithm so size nudges the order rather than dictating it. A street
  has neither, so it ranks by the population of the place it is in
  (`place_population` in the index), and so does a district, people of its
  own or not: `Marszałkowska` is Warszawa's first, `Nowa Huta` the district
  of Kraków before the villages of the name, and `Düsseldorf, Holthausen` is
  Düsseldorf's before the one in Mülheim. A place, a district or a country
  counts as 30 people at least, whatever its size says, so a village with no
  population in OSM and no border is not ranked under its own streets; below
  that, size still orders namesakes, within a few hundredths.

Both apply only when there is a `q`; without one, results are sorted by size
anyway.

A word typed whole counts for more than the same letters starting a longer
word: `Lublin` is Lublin before Lubliniec, and `Świdnicka Wrocław` is in
Wrocław before Kąty Wrocławskie. A translation typed whole — `Warsaw` —
counts as the native name typed whole. And the name of the place something
is in counts above the rest of its ancestry, since a city is often called
what its region is: `Calle de Granada 28, Madrid` is in Madrid, not in
Leganés in the Comunidad de Madrid. A district's own name is not searched
again in the districts above it: Mülheim's Holthausen lies in
Menden-Holthausen, which for it is Menden. A whole name among the words
typed counts above its words found apart (three times) — `Berlin,
Friedrichshain` is Friedrichshain before Friedrichshain-Kreuzberg — up to
twelve words long and as written, commas too: `Porto, Aldoar, Foz do Douro e
Nevogilde` is that parish before Foz do Douro inside it. The post town a
street's houses name counts for half of what its ancestry does (see
[Addresses](data-model.md#addresses)).

`prefer=lon,lat` is where the person asking is. Of the hundred streets called
Floriańska the one in their city comes first, which no text can decide.
Distance takes at most 40% of a score — nothing within 5 km, half of that
40% at 55 km — so it decides between results otherwise alike and does not bury
one that is not: `Warszawa` typed in Kraków is still the capital. Unlike
`near`, it leaves nothing out.

## Addresses

An address is a house number and what it is a house number on; how they are
built is in the [data model](data-model.md#addresses).

```
GET /api/addresses/?within=lakowa-gdansk        # a street, in walking order
GET /api/search/?q=Łąkowa 5
```

Suggestions the way a map offers them — a street first, then its number —
are two requests:

```
GET /api/search/?q=florianska kr&exclude_type=addresses    # streets and places
GET /api/addresses/?within=florianska-krakow&q=14          # that street's 14, 14a, 140
```

Ordering is by house number by default for an addresses-only request, because
an address has no size worth sorting by. `?order=number` asks for it anywhere.
A keyword sorts `1, 10, 11, 2` and an integer cannot hold `12a` or `5/7`, so
the leading integer orders and the raw number breaks ties: `1, 2, 3, 3 B, 5/7,
10, 12, 12a`. What has no leading digit — British units like `Unit 10`,
Finnish stairwells like `B 20` — sorts last; across seven extracts and 36
million addresses that was at most 0.2% of any country (measured in
September 2026).

Among addresses the number typed comes first: `14`, then `14a`, then `142`.

What is typed around an address and is no word of a name is read for what it
is: `ul.` is dropped; `al.`, `os.` and `pl.`, and `Aleja`, `Osiedle` and `Plac`
typed whole, are required only while something has them (the relaxed stage);
a postcode (`31-019`, or `22299` beside a house number; the forms of other
countries too, such as `L-2614`, `SW1A 1AA`, `1012 LG` or `111 51`, where an
address puts its postcode) ranks the addresses that have it first, and their
street, town and district (see [Postcodes](#postcodes)), and a flat (`14/3`, `14 m. 3`) finds house 14 — or a house
numbered `14/3`, ahead of it, where there is one. A letter after the slash is
no flat: `15/a` is the house of that number.

A number can be a district's as well: Düsseldorf has Stadtbezirk 1 to 10, and
"Hagener Straße 7, Düsseldorf" found the street, which lies in Stadtbezirk 7,
with every word typed and before house 7. A street not named with any of the
numbers typed is worth half when one was, so the house comes first; 3 Maja,
named with its number, is still found before 3 Maja 3.

The words of a street's kind are read abbreviated in other languages as well:
`Berliner Str.` and `Hauptstr.` are Straße, `Abbey Rd` is Road, `bd
Haussmann` boulevard, `V.le Europa` viale, `Avda. de América` avenida. A query
does not say its country, so every language's abbreviations apply together
and none is required of a result: what one stands for only ranks. `St` is
not in the table, being street and saint both; the index reads it as either
(see [Languages](#languages)). The table is in `api/street_words.py`.

## Postcodes

A house carries its postcode as OSM tags it (`postcode`). A street, a place
and a district carry those of their houses (`postcodes`), the most carried
first, 5,000 at most: a postcode counts where 1% of its houses with a
postcode carry it, and a thousandth of all of them, or where it has half the
houses of a postcode of 50 or more, or of one of digits that is read typed
alone (`31-019`, `10115`, `8001`, `111 51`) in a form a tenth of the
country's postcodes have, whatever its size: Kraków has 31-019, 27 houses of
Floriańska and św. Tomasza, and not a house's typo `2024`. A few houses of Kraków's thousands with
Wieliczka's postcode, typos or the city's edge, are neither, and would put
Kraków first for it, nor are three of a city where few carry one; one house
of a street of fifty is the first, where, as in Ireland, a postcode is each
house's own, and Luxembourg's 1420, 230 of the city's 25,000 houses, is the
second. A code of a street's piece — `SW1A 1AA`, `1012 LG`, an Eircode,
Portugal's `1000-001`, a ZIP+4 — is its street's and its houses', not the
city's. A result leaves `postcodes` out, as a list leaves out
the geometry, with the geometry or without it: the detail endpoint has it, and
so has a list asked for it by `fields`.

```
GET /api/search/?q=31-019                       # Kraków, Floriańska and św. Tomasza, their houses
GET /api/search/?q=Floriańska 14&postcode=31-019
GET /api/streets/?postcode=31-019,31-006
```

A postcode typed alone — `31-019`, `PL-31-019`, `D-10115`, `CH-8001`,
`SW1A 1AA`, `D02 X285`, `1012 LG`, `111 51` — finds what carries it, ranked
by what it is and by its size or its place's, as any search ranks what it
finds equally well: a town before its districts, its streets and its houses,
and the houses of a street together in walking order. Where nothing carries
it, it is looked for in names as before.

Digits alone — `31019`, `10115`, `8001` — are asked for by name as well, in
the same request, and are a postcode where the first name found, that of the
first page whatever the page asked, has them not: they are as
often a house number asked of a street (`/api/addresses/?within=<street>&q=1234`),
a year in a street's name (`1905`) or the start of an address being typed
(`1600 Pennsylvania Avenue`). So are letters and digits, as a road is
numbered — `A-7052` is a road of Andalusia, `GI-6421` of Girona — and three
digits and two, `123 45` on the way to `123 45th Street`. A name has them
where its words have them whole, as typed, the last of several as the start
of one: house 14201 has no `1420`, nor a house numbered 10115 in Dallas
`D-10115`, nor Łącko 1420 `L-1420`. Not three digits: Iceland's postcodes have
three, and so do the house numbers asked of a street, and Laugavegur 101 is
in Reykjavík 101. A country's letters before a postcode are read only where
they are a country's (`BV-1468` is a road of Barcelona), and `1234 NE` is a
house and a quarter of an American town, not a Dutch postcode.

Five digits typed bare are read as Poland writes them, `31-019`, and as
Sweden, Czechia, Slovakia and Greece do, `111 51`, and what carries it as
typed ranks first, whatever it is: `10115` is Berlin's houses before Olsztyn's
`10-115`, packs of several countries together. Typed as
one of them writes them, `111 51` or `31-019`, they are that alone. A
country's letters choose the reading: `PL-10115` is Olsztyn's `10-115` and
not Berlin's, `CZ-11000` Prague's `110 00` and, as Czech and Swedish addresses
carry them bare too, `11000`, `D-10115` no other. They choose no country,
which the index does not know: `D-10115` is any `10115`.

`?postcode=` is a filter, with `q` or without it: only what carries one of the
postcodes, in any of the forms above. A country and a division carry none,
and are never found by it. A filter ranks nothing, so five digits typed bare
let in each of their readings: `?postcode=10115` lists Olsztyn's `10-115` and
Stockholm's `101 15` beside Berlin's; `D-10115` is Berlin's form alone.

Typed beside an address, a postcode is no filter: it ranks what carries it
higher, the house most and its street, town and district less, so that the
house of the number typed comes before its street though it carries none,
and one typed wrong still finds the house.

A pack built before the postcodes of streets and places has them only on its
houses: there a postcode finds the houses alone.

## Reverse geocoding

```
GET /api/reverse/?point=19.9420,50.0645
GET /api/reverse/?point=19.9420,50.0645&radius=50m&fields=suggest
```

`point` is `lon,lat`, as `near` and `prefer` take it. The answer is the
nearest address within `radius` (100 m when not given, at most 1 km); where
there is none, the nearest street whose line passes within it; where there is
none of those either, the place the point is in — the smallest whose border
holds it, unless a place drawn as a point inside that border, and in no
other border that does not hold the point, is within 1 km (a village of a
municipality drawn as one place: Bagenkop in Langeland), or, where no border
does, the nearest place, by its border or, drawn as a point, by that point. A
point that is in no country nor any division of one, out at sea, answers with
nothing.

```mermaid
flowchart TD
    P["point, and radius: 100 m unless given, 1 km at most"] --> A{"An address within the radius?"}
    A -->|yes| RA["The nearest address"]
    A -->|no| S{"A street within 100 m, then 300 m, then the radius?"}
    S -->|yes| RS["The nearest street, by its line"]
    S -->|no| H{"A place whose border holds the point?"}
    H -->|yes| V{"A place drawn as a point within 1 km, inside that border and in no other that misses the point?"}
    V -->|yes| RV["That place, by its point"]
    V -->|no| RH["The smallest of them"]
    H -->|no| L{"In a country, or in a division of one?"}
    L -->|yes| RN["The nearest place, by its border or its point"]
    L -->|no| N["Nothing"]
```

Streets are looked for a step at a time, each step below the radius and then
the radius itself: the index sorts a street by its centre only, which says
little of a long one running by, so every street whose line passes through a
box round the point is read and measured, and the first step with a street
within it has the nearest of them all. The smallest border holding the point
is the smallest by a known area: an area of 0 is a border that would not
project, and comes after every known one. The nearest place where no border
holds the point is asked for last, only when nothing before it answered,
within 5 km, then 50 km, then 500 km, then without a bound; the ten places
whose centres are nearest are measured, and then the bordered places that
pass nearer still. Distances are along the Earth's surface, and a line or a
border across the 180th meridian is measured as one piece. The divisions
count for being on land because a state of the United States is packed
without its country.

The result is a search result, without `score`, with two more fields:

| Field | Meaning |
|---|---|
| `distance_m` | metres from the point to the address; to the nearest point of the street's line; to a place's border, 0 inside it, or to its centre where it is drawn as a point |
| `accuracy_m` | how sure the answer is, in metres: for an address its distance, and `"Unknown"` for a street or a place |

```json
{
  "total": 1,
  "results": [
    {
      "type": "addresses",
      "name": "Floriańska 14",
      "path": ["Polska", "województwo małopolskie", "Kraków", "Stare Miasto", "Floriańska", "Floriańska 14"],
      "center": {"lon": 19.942, "lat": 50.0645},
      "distance_m": 12.4,
      "accuracy_m": 12.4
    }
  ]
}
```

The example is abridged, as the search one is. There is no `page` or
`page_size`: the answer is one result or none.

`fields`, `geometry` and `lang` work as they do for search. Where some
shards failed, the answer is what the others found, with `"partial": true`:
one shard of one country does not take every country's answer with it. A
503 says a search was rejected outright or ran out of time, every shard of
one failed, or the box round the point held more streets or places than are
read (2000), rather than answering from part of it. Everything is read from
the index, so any pack answers it: an address is a point there, the building
it was drawn as averaged into one, and its distance is to that point.

## Languages

OSM carries translations as `name:<lang>`, and `lang` asks for them:

```
GET /api/search/?q=deutschland&lang=pl      → "Niemcy"
GET /api/search/?q=belfast&lang=pl          → ancestry as "Wielka Brytania › …"
```

`lang` is a language as OSM's tags name it: `pl`, `de`, `sr-Latn`. Anything
without a translation keeps the name OSM stored, which is most things:
coverage runs opposite to row count (see
[Localized names](data-model.md#localized-names)). Every translation is
searchable whatever `lang` says, so "niemcy" finds Deutschland.

An address keeps its name in every language: it is named for its street and
number, and the translations on it are those of the shop or hotel mapped
there. Its ancestry is translated like any other.

The ancestors' names are looked up once and remembered for
`LOCATIONS_ANCESTOR_NAMES_CACHE_TIMEOUT` seconds (an hour by default) in
Django's default cache: an ancestor's document is read whole to give them,
border included, and asked on every request that took a suggestion from
10 ms to 190 ms (measured in November 2026). A newer pack's names are seen
once an entry expires.

Each ancestor is looked up in its hit's own pack. A slug is unique per type
within a pack, not across the packs loaded together, and asked of all of
them London, Ontario was named "Londyn" with `lang=pl`, for London, England.
Each state of the US is a pack of its own, so Moscow, Pennsylvania was named
for Moscow, Idaho. The pack is read from the name of the hit's index, and
each slug comes back with the indexes that have it, read to their packs by
their names: one search a type for the whole page, and the API needs no more
of the cluster than searching. An ancestor the hit's pack does not
have keeps its name, and is not given a namesake's from another pack, except
the country of a US state, which is looked up in the `us` pack. While a shard
does not answer, as a red index's, an ancestor found in its own pack is still
named; one that is not is left as it is and asked again the next time.

Names are read the way they are written. A dot between two letters ends a
word, so "a.d.Saale" is found by "Saale" and by "a.d. Saale"; and a saint is
St, Sankt, Saint or Sint whichever the data has: "Sankt Pauli" finds
Hamburg's St. Pauli and "St. Peter-Ording" Sankt Peter-Ording.

### Latin letters

Where a name is written in another script, the index also has it in Latin
letters, as `names['und-Latn']`. It is found like a translation, and the
ancestors' names are in `ancestry_latin`, so "Egnatias 24 Thessaloniki" finds
the house as "Εγνατίας 24, Θεσσαλονίκη" does. A language written in Latin
letters that has no translation is answered with it:

```
GET /api/search/?q=kalamaki&lang=en     → "Kalamaki" (Καλαμάκι, no name:en)
GET /api/search/?q=kalamaki&lang=ru     → "Καλαμάκι": Russian is not written so
```

Each script goes by the romanization its country made official, the one on its
road signs, not a letter for a letter (`utils/romanize.py`):

| Script | System | |
|---|---|---|
| Greek | ELOT 743 | Θεσσαλονίκη Thessaloniki, Αυλώνας Avlonas, Ευκαρπία Efkarpia |
| Ukrainian | national, 2010 | Київ Kyiv, Харків Kharkiv, Запоріжжя Zaporizhzhia |
| Bulgarian | Streamlined System, 2009 | Търговище Targovishte, София Sofia |
| Serbian | the Latin alphabet | Чачак Čačak, Ћуприја Ćuprija |
| Macedonian | official | Ѓевгелија Gjevgelija, Кичево Kichevo |
| Belarusian | national, 2007 | Магілёў Mahilioŭ, Гомель Homieĺ |
| Russian (Moldova) | BGN/PCGN | Тирасполь Tiraspol |
| Georgian | national, 2002, without the ejectives' apostrophes | ქუთაისი Kutaisi, მცხეთა Mtskheta |
| Armenian | BGN/PCGN | Երևան Yerevan, Գյումրի Gyumri |

Cyrillic reads differently in each language, Г h in Ukraine and g in Bulgaria,
so it goes by the country the pack is built for. A Latin name a mapper gave,
`name:sr-Latn`, stands. A name given in both scripts, "Bosna i Hercegovina /
Босна и Херцеговина", is one name in Latin letters, "Bosna i Hercegovina";
halves that differ once romanized are both kept. The Latin names are made
when the index is built: a pack built before 0.4.5 has none (see
[What an older pack lacks](packs.md#what-an-older-pack-lacks)).

## Slugs

A location is identified by its `type`, its country and its `slug`: a slug
is unique within one database and one type, not across them — `centrum` is a
place in Poland and in Denmark. A database is a country's, but for the United
States, built a state at a time: there a slug is unique within a state, and
two states' `springfield` are told apart by the state's slug. That is what
the detail endpoint takes, `/<type>/<slug>/?within=<country or state slug>`.
Why slugs are made so is in the [data model](data-model.md#slugs).

With several countries loaded together a slug can name more than one
location. Where it happens the detail endpoint says so rather than picking
one, because the winner would otherwise be whichever shard answered first:

```
GET /api/streets/dale/
409 {"detail": "2 locations share the slug 'dale'. A slug is unique within a
      country, not across them; add ?within=<ancestor slug> to choose.",
     "candidates": [...]}

GET /api/streets/dale/?within=polska
200 {...}
```

Each candidate has its `slug`, `name` and `ancestry_slugs`, up to ten of
them. With one country loaded this cannot happen at all, unless it is the
United States, whose states are packs of their own.

Houses that shared a slug — the same number twice on a street that runs
through two villages, or in a village numbered without streets — each have
one of their own, the slug they shared and something that tells them apart:
`ostergade-12-rudkobing`, `ostergade-12-bagenkop`. Asked for the slug they
shared, the detail endpoint answers 409 with them as candidates.

Within a country a slug is unique per type, not across types: the city of
Antwerpen and the province around it are both `antwerpen`, so
`?within=antwerpen` is the province. `?within=places:antwerpen` is the city
alone.

A slug an earlier pack gave is not served by the API itself; the
[old-slug middleware](data-model.md#old-slugs) redirects it.
