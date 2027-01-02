# The data model

The import writes a country into six GeoDjango models in PostGIS; the
recalculation derives slugs and ancestry there; the reindex turns every row
into an OpenSearch document, which is what the [API](api.md) and the
[packs](packs.md) carry. The API reads only the indexes, so a site that serves
only packs leaves the tables empty; the one thing that reads them there is the
[subdomain middleware](#subdomain-middleware).

The Django app label is `locations`, so the tables are `locations_*`. It
predates the package's name and is kept so that databases made before it
keep their tables and migration history.

## Models

| Model | Geometry | Notes |
|---|---|---|
| `Country` | `MultiPolygon` | ISO alpha-2/alpha-3 and UN codes |
| `CountrySubarea` | `MultiPolygon` | regions, voivodeships, counties |
| `Place` | `MultiPolygon`, or a point | cities, towns, villages, hamlets, and the United States' census-designated places; a village mapped as a node has a centre and no border |
| `PlaceSubarea` | `MultiPolygon`, or a point | districts: an administrative border, a `place=suburb` / `quarter` outline, or such a node |
| `Street` | `MultiLineString` | ordered by length |
| `Address` | `Point` | house number, its street and its settlement |

Every model has `name`, `slug`, `names` (the translations), `center` (a point
inside the border, for anything with one) and `bbox`. The bordered ones have
`area` in km², `population`, and `seat` and `seat_name`, where the
administration sits, which for a ring-shaped county is outside the county.
All but `Country` carry their OSM ids (`node_osm_id`, `way_osm_id`,
`relation_osm_id`) and the `admin_level` they came from; country subareas,
places and place subareas also their `wikidata` item and `population_source`.

The level is kept on the row and indexed, because once several countries
share an index the model alone stops being enough to say what something is:
country subareas then hold English constituent countries, English counties,
Danish regions and Polish gminy all at once. `?admin_level=4` separates
them.

The `search_vector` and `search_vector_name` columns are left from before the
search moved to OpenSearch. Nothing in the package reads them, and
`locations_recalculate_all` no longer fills them;
`locations_recalculate_denormalized_fields --search-vector-only` still does,
for anything downstream that reads them, from the ancestry the rows have.

### Merged rows

All but `Country` carry an `is_merged` flag: OSM frequently represents one
real-world place as several relations, ways and nodes, and the import pipeline
marks the redundant copies rather than deleting them. `merged_into` names the
row a copy went into. Use the manager helpers `Model.objects.not_merged()` /
`.merged()` to filter.

Nothing in this package deletes rows. Merged rows stay in PostGIS and are left
out of the index; the location they went into carries their OSM ids in
`osm.merged_node_ids`, `merged_way_ids` and `merged_relation_ids`, which is
how a link to a merged row's old slug is still followed (see
[Old slugs](#old-slugs)).

## Ancestry

Ancestry is denormalised onto each row as arrays of `[name, slug]` pairs, one
array per level above it: `country`, `countrysubarea`, `place`,
`placesubarea`, and `street` for addresses. A street row knows its city and
region without a join, and an address can print its whole parent path,
`Polska › pomorskie › Gdańsk › Łąkowa › Łąkowa 5`. A level can hold several
pairs: a place lies in a voivodeship, a powiat and a gmina, all country
subareas.

```mermaid
flowchart TD
    C["Country, index countries"] --> CS["CountrySubarea, index country-subareas"]
    CS --> P["Place, index places"]
    C -.-> P
    P --> PS["PlaceSubarea, index place-subareas"]
    PS --> S["Street, index streets"]
    P -.-> S
    S --> A["Address, index addresses"]
    P -.-> A
```

A dashed line is a level that can be missing: a place in a country without
divisions, a street in no district, a house numbered on a place rather than
a street.

The index flattens the arrays: `ancestry` is a list of `{"level", "slug",
"name"}`, and `ancestry_slugs`, `ancestry_names`, `place_names` (the places
alone) and `ancestry_latin` (the names in Latin letters) are copies a query
can filter and search without a nested query. The `within` parameter filters
on `ancestry_slugs`, or on `ancestry` for `within=places:antwerpen`.

A row in a place is in that place's country and country subarea by
construction, so streets and addresses inherit those from their place rather
than being tested against every ancestor's border; the recalculation walks
the hierarchy from the top down, settling each level's slugs before pushing
them below. `locations_recalculate_all` prints each phase, and what it cost.

### A point in the sea

Borders are clipped to the coastline (see [The coastline,
once](building.md#the-coastline-once)), and a row's ancestors are the borders
that contain its centre. A place drawn as a point just off the shore — a
harbour village at the quay's edge, a hamlet named for its cove — was inside
no border at all. It got no country, and its country's pack left it out:
79 of 82 such points across 43 countries, Port Bannatyne on Bute among them,
69 of them within 100 m of the shore.

So a place or a district with no border of its own, whose centre is on no
land, is placed by the nearest shore within 5 km instead. The distance is
measured in metres, as degrees of longitude shrink towards the pole, and the
same reach in metres is what lets a scoped run (`--country`) claim a row
outside every border.

A point on the land, along the line from the row, stands in for its centre,
and every level is what contains that point, as for any centre. The point is
the first of these that qualifies:
1. 22 m inland (`INLAND_METRES`), twice the coastline's simplification. The
   clip rewrites a coastal border only when cutting it changed it enough, so
   a border drawn along the coastline can keep a coast a few metres inland of
   the simplified land. Taken only if it is reached over land (across the
   seams of the tiles land is cut into), and lies inside every border the
   10 cm point is in: deeper, not
   across a harbour's gap to the quay beyond, nor sideways over a border.
2. 10 cm inland.
3. Off the tip of a spit, where the line from the row runs on into the
   water: a point of the land 10 cm from the tip.
4. The shore itself.

The point that qualifies must:
- lie inside a country of the database. So a point off a neighbour's shore
  stays the neighbour's: it is the nearest land that places a row, not the
  nearest border;
- lie inside every border that contains the row itself. A border the clip
  left as it was can reach over the water, and the row in it keeps it; the
  point on land only adds what that border does not answer, and never takes
  the other bank of an estuary.

Shores are tried nearest first, one for each stretch of coast (a segment of
a land tile), so both banks of an estuary are tried. A shore in a country of the database that
gives no such point is passed over for the next: the near bank of an
estuary can be the other county's, outside the border the row is in. A
shore in no country of the database ends the search.

All of this is decided as of the whole database, also in a scoped run,
which then keeps only the rows its own country places. A scoped run's
scope claims the fresh points at sea that its country's land places, since
the nearest border can be a neighbour's that still reaches over the water.

A place whose point on land falls in a town of its own name, or that lies
within 1 km of a place of its name, is that place drawn again in its
harbour, and is left out as before. On land the importer folds such a point
into the place when it lies inside the border or within about 50 m of it.

Only points are placed so. An area the clip found next to no land in (under
1%) loses its border, keeps its centre out in the water, and claims nothing.

A row nothing places keeps what the push-down gives it: one in a border no
land within reach is in, such as a fairway's, or one the first 1,000 shores
do not place. The
centre itself is not moved, so the index and the API give it where OSM has
it. A database without land tiles (`<table>_subdivided`, which the clip
makes) has no clipped borders, and nothing is done.

### Why the big tables have fillfactor 70

Pushing ancestry down rewrites rows, and a rewrite in PostgreSQL is a new row
version; the tables used to end up mostly dead rows (the costs are in
[Measurements](development.md#recalculation)). Those rewrites touch only the
denormalised arrays, which no index covers, so they can be HOT updates: the
new version goes on the same page and none of the indexes on
`locations_address` is touched. HOT needs free space on the page, so the two
big tables, streets and addresses, are created with `fillfactor = 70`
(migration 0039). An existing database needs a rewrite before that takes
effect:

```bash
make dbshell
=> VACUUM FULL locations_street;
=> VACUUM FULL locations_address;
```

Do not add an index over `country`, `countrysubarea`, `place`, `placesubarea` or
`street` on those tables without measuring a recalculation afterwards: it makes
every one of those rewrites non-HOT again, whatever the fillfactor. There is a
test that fails if one appears.

## Districts drawn as an area

A district with an administrative border is taken by each country's rules,
by its `admin_level`. Many are drawn otherwise: `place=suburb` or
`place=quarter` on an outline of their own, a closed way or a relation that
is no administrative border. Examples are Lisbon's Alfama and Bairro Alto,
Monte Estoril, Bari's Palese and Zürich's quarters. Taginfo counts some
hundreds a country.

These are place subareas with that border, in every country. The rules
are:
- A way the country's rules take as a place stays a place.
- A relation is taken only when it is a multipolygon or a boundary that is not
  administrative, and the country's rules take it as no region, place or
  district.
- A district point of the same name inside one is merged into it, as into any
  district border.
- An area has no `admin_level`, whatever its tags say. That is how the merge
  tells it from an administrative border.
- An area named as the place around it, and no larger, adds nothing, as such
  a point adds nothing. A suburb ten times the size of the village of its
  name in it stays a district.
- An area and a border of its name, one holding the other's centre, are that
  district drawn twice: a way and the relation made of it, or an outline in
  or around an administrative district of the name. The area is merged into
  the administrative one (the smallest, as a point is), or else into the
  larger (the one imported first, of two alike). A district point inside it goes on with it. An area that
  others were merged into is their outlines together, so a street in a part
  only one of them covered keeps the district; an administrative border
  stays the one the country draws.
- Areas of one name that do not overlap stay two: a municipality may have an
  Ortskern in each village. A district point is merged into an area it lies
  in, but not into one it is only beside (that rule is for administrative
  borders).
- Administrative borders of one name in a place are joined, those whose
  centre is inside the place's border: not inside its bounding box, which
  reaches over the neighbours, where two of theirs called Centrum were one.
  Areas take no part in that. What this leaves as it was:
  - a piece whose centre is outside its town's border is not joined (none
    in Poland: of its 3,874, the 177 in no town's border have no namesake
    near);
  - a district inside two places' borders can join their namesakes (3 in
    Poland, none with a namesake there);
  - an update over a database built before 0.4.28 keeps a join of two
    towns, as it undoes no merge (below), and writes the base's own
    outline: the other town's part is in no district until the database is
    built again.
- As with every merged row, an update over a database does not undo a merge
  that a newer extract would not make.
- Streets and addresses inside an area have it as their district.

## Census-designated places in the United States

A US town with no government of its own has no administrative boundary.
The Census Bureau draws one, a census-designated place (CDP), and many such
towns are known by it: Florence-Graham, Security-Widefield, Kendall West.
Those tagged `boundary=census` with `place` have always been places. The
others are places too, where the Census Bureau's own list has a CDP of
their name there and OSM has no town of their name there. They are drawn
as:
- `boundary=census` with a `border_type` of a designated place, or with
  none. A county division or a tribal tract is not one. One tagged as a
  district (`place=suburb`, `quarter`) is imported as a district;
- `boundary=statistical` with a `border_type` of a designated place
  (Maryland's, Connecticut's);
- the TIGER import's closed ways of 2008, `boundary=administrative` with
  `place=locality` and no `admin_level`.

The list is the Census Bureau's Gazetteer of places, a work of the US
government in the public domain: 12,523 CDPs and Puerto Rico's 292
comunidades and zonas urbanas, each with its internal point and area, in
`data/us_census_places.tsv.gz`, written by `scripts/us_census_places.py`
(the 2023 one; write it again after a census). The Gazetteer has no Island
Areas, so the Virgin Islands' census areas stay out, as before. An outline
is the CDP when the list has one of its name whose point is in or within
about 50 m of it, and the outline is not more than three times its area
and 5 km². Names are matched as the Census Bureau writes them: " CDP" after
it or not, without the ʻokina or apostrophes, St. for Saint, Mt. for Mount
(ʻEwa Beach is its Ewa Beach). Towns are matched the same way. Tags alone took
Hawaii's districts (Hamakua, South Kona, a sixth of an island each), a
county division of a CDP's name, and an outline the TIGER import drew in
2008 of a CDP a city has taken in since.

"No town of their name there" means that nothing the import takes as a place
in the state, but another designated place, has the same name written any
way (a dash or a hyphen, with or without " CDP" after it) there:
- a point inside the outline or within about 50 m of it;
- or an outline (a town's way, an incorporated place's boundary, a census one
  with `place`) whose inner point is in or by it, or which holds the CDP's.

Where one does, it stays the place and the CDP is left out: Claymont,
Delaware is a town's point in the Claymont CDP. A town of another name, as
Oxon Hill in Oxon Hill-Glassmanor, does not count, and stays a place of its
own though it is the CDP's label. Nor does a point a boundary of another
name takes for its label: Marlboro, the label of Marlboro Township, is never
a place, so the Marlboro CDP is (when the township is imported). A town
drawn as a relation counts by its label too, where it lies inside it: that
is its centre.

One CDP drawn twice (the TIGER way and a relation), under one spelling or
two ("Kukuihaele" and "Kukuihaele CDP"), is taken once, the relation over
the way.

An update (`locations_update`) flags a CDP an earlier run imported, and this
one leaves out, as merged, with the nodes (so a merge run on its own, or
after an import that died in the address pass, sees it too): once OSM has the town's point, the point is the
place. A later update that takes it again unflags it, unless a place of its
name is still at the spot: an update deletes nothing, so a town's row stays
when OSM deletes its point.

## Districts without a border

A district need not have a border. Dortmund's Dorstfeld, Dresden's Löbtau and
Łódź's Bałuty are `place=suburb` nodes -- Bałuty's border is named
"Łódź-Bałuty" -- and a district people name that the data lacks is worse than
one without an outline. `place=suburb` and `place=quarter` nodes are place
subareas with a centre and no geometry, as a village mapped as a node is a
place. One that lies inside a district border of its own name is that
district mapped twice and is merged into it; `place=neighbourhood` is left
out, being estates, many to a district.

A place drawn as a point inside a district of its name in the same city --
Deurne in Antwerpen -- is kept as a place, and marked in the index as the
district's twin (`twin_of`): search leaves it out and the district answers for
both, ranked by the point's population when it has none of its own.

## Addresses

An address is a house number and what it is a house number on. They are the
one thing here that knows where a street is rather than inferring it: 64% of
Poland's addressed features and 80% of Britain's name both their street and
their settlement, against 0.6% of roads carrying `addr:city` themselves
(counted in September 2026).

An address is named for what its number hangs on: the street, or without one
the `addr:place` — a village, or an estate numbered without streets, as much
of Nowa Huta is: `Osiedle Urocze 1`. The town in `addr:city` is its
settlement, not its name. It carries no translations: the `name:*` tags of
what is mapped at an address belong to the shop or the hotel.

A street is in the settlement its addresses name, and in the places that one
is in, so a street in Linköping is in Linköpings kommun too. The settlement
has to be where the street is: inside the smallest place whose border holds
the street, or that place itself. A street no border holds takes the nearest
place of that name within 25 km. Anywhere else, the name is another town's,
and the street stays in the place its position puts it in. A street joined
from pieces of one name reads the addresses along the whole of it, and keeps
the position of the piece that stays, a point on its line: a recalculation
run again places it where the first did.

Except for a city whose body is a region. London is a point in the City of
Westminster and the seat of Greater London, whose boroughs are the places,
and every borough's addresses name London. A street in a place also takes
the seat of the smallest region that place is in, when the seat is a point
inside the region and no place's seat, and keeps its own places before it:
Barry Road is in the London Borough of Southwark and in London. Stockholm is
the seat of Stockholms kommun, so a street of Huddinge naming its post town
Stockholm stays in Huddinge.

It is found by its post town all the same. America addresses by post office:
Lehigh Avenue is in Lackawanna and its houses say Buffalo. A street keeps the
three settlements its houses name most, each named by at least two of them,
and the index searches those its ancestry does not have as `postal_names`; an
address its own `addr:city`. "Lehigh Avenue Buffalo" finds it in Lackawanna,
and "Elm Street Buffalo" the Elm Street in Buffalo first: the post town counts
for half of what the ancestry does. The path is unchanged.

A street, a place and a district carry the postcodes of their houses as
`postcodes`, the most carried first and 5,000 at most, each carried by
1% of its houses with a postcode and a thousandth of all, or by half of a
postcode's houses where it has 50 or more, or is of digits as one typed alone
is read and in a form a tenth of the country's postcodes have (a few houses
of a city's thousands with the next town's postcode are neither, nor its
houses within the city's border; one of a street of two is the first, and a
city has each of its own by the second, Kraków the 27 houses of 31-019, but
not a typo's 2024; a code of a street's piece, a British, Dutch or
Portuguese one or a ZIP+4, is its street's alone). A
postcode typed alone finds them by it: see the
[API](api.md#postcodes). The last phase of the recalculation writes them,
once every address has its street, place and district, and only where they
change.

An address is on the street it names: the nearest of that name within 100 m,
or failing that the one of that name in its own place, however far — a block
set back across a courtyard is still on its street. One name in one place is
one street, its pieces joined, so there is only ever one to choose. And a
house is one address however many times the extract has it — a building, the
shops in it, an address point beside it: one number on one street within
100 m. It stands where its building outlines are, or its points where it has
none. Then a house of no street whose name is a house's of a street in its
place -- `Plac Defilad 1` of `addr:place=Plac Defilad` beside `Plac Defilad 1`
of `addr:street` in Warsaw, a village's of its name beside the street of it
-- goes into that house, the nearest of them within 100 m, whole. The house
of the street stays as it is and where it is, and is found on its street;
OSM's house of no street does not go into a register's. Poland had 874 of
them in its build of 2027-01-01.

Addresses are read in a pass of their own rather than cached with everything
else: 62.6% of them are building outlines, whose node references come to 43.9
million for Poland, more than the import can afford to hold. The pass re-reads
the extract once the country border is known, so each address is filtered as
it arrives and nothing is kept.

A building drawn as a multipolygon relation carries its address on the
relation, and landmarks often are: a church, a bank, a museum. The pass reads
those too. A first pass over the relations picks the multipolygons with a
house number and a `building` tag, and the pass that reads the addresses
assembles their outlines from their member ways (`osmium`'s area manager),
each as its last way goes by. Such an address stands at the average of its
largest outer ring, not between buildings drawn as one, and keeps the
relation's id; with a point of the same house it is the outline the house
stands at. A multipolygon without `building` is grounds rather than a house
-- a school's, an industrial estate -- and is not read, nor a `type=site`,
`type=building` or `type=boundary` relation: a parish with its office's
address would stand out in the fields. The area manager wants the extract
sorted by type and id, one version of each object, and stops halfway through
one that is not, so they are read only from an extract whose header says it
is: Geofabrik's do, and the merged and cut extracts written from them do from
0.4.28 (one written before is written again: it counts as out of date), and
`locations_update` keeps saying it of an extract it brings up to date. From any other,
a file edited by hand or an Overpass export, they are left out with a warning;
`osmium sort` makes it one. Packs built before 0.4.28 have no addresses on
relations.

### Addresses from a country's register

OSM's addresses are where somebody mapped them. A country's register of
addresses holds the houses nobody has mapped yet, and the import adds them
once OSM's are written; so far Poland's, the address points of PRG
(Państwowy Rejestr Granic, GUGiK), Finland's, the open addresses of Ryhti
(Syke), Switzerland's and Liechtenstein's, the official directory of
building addresses swisstopo publishes, Austria's, the address register
of BEV, and Belgium's, BeST-Address, which the FPS BOSA makes of the three
regions' registers. Of PRG's 8,624,700 points of
2026-12-23, 493,238 (5.7%) had no OSM address, 65,000 of them none within
100 m; of Ryhti's 1.9 million addresses of 2026-12-29 about 1.1 million (58%)
were not among OSM's 853,588, 933,000 of them with none within 100 m; of
swisstopo's 2.47 million real Swiss addresses with a number of their own,
341,415 (13.8%), and 516 of Liechtenstein's 12,733; of BEV's 2.5 million
houses of 2026-10-01, about 276,685 (11%); of BeST's 4.6 million of
December 2026, 606,665 (13.2%): 345,720 in Flanders, 259,510 in Wallonia and
1,435 in Brussels.

A house is in both more often than not, under names written two ways. A
point is OSM's house where an OSM address has its town, street and number
within a kilometre — the street as OSM would begin it, `Floriańska` for
`ul. Floriańska`, `Aleja Róż` for `al. Róż`, and the number as written,
`1-3` no `13` — of the points that take one OSM house, those within 100 m
of the nearest, so that of two villages `Nowa Wieś` 600 m apart OSM's house
14 is one's and the other's is added. Failing that, a point is the OSM house
of its number within 50 m under another name, not one of an OSM house paired
already (its building and the shop in it, until the recalculation merges
them): OSM's `Tadeusza Kościuszki` for PRG's `Kościuszki`, `Generała Józefa
Bema` for `Bema`. Its street's first, failing that the nearest, and one point
for one OSM house, again its street's first: `Leśna 1` at the corner of the
`Tadeusza Kościuszki 1` OSM has is added where the register has a
`Kościuszki 1` there too, nearer or not. Where the two name two streets, the
last word of the register's not in OSM's, only within 25 m: of the 17,102 such
pairs (December 2026), 87% were within 10 m, many a street renamed; of 40 of
the 672 beyond 25 m, 27 were the house beside (`Sportowa 1`, `Chłodna 1`), 9
a square's corner and 4 one name written otherwise (`Tysiąclecia PP`), which
the pack has twice. Those change nothing
OSM has but a missing postcode: an OSM house without one takes the
register's, where the names agree or OSM's is the name it gives the
register's street, and carries `postcode_registry`, the register's code.

The rest are added, as OSM would tag them, and each street named as OSM
names it: the name most of the street's houses OSM has carry, where it has
the word the register's ends with (not `Leśna` for `Polna`, the corner
house numbered 5 on both) and, for a house paired by its number alone, where
each name ends in a word of the other (not `Polna Boczna` for `Polna`, a
house where it branches off); where OSM has none of its houses, the OSM
street within 100 m of them whose name and the register's are so too
(`Generała Józefa Bema`); otherwise the register's, begun as OSM begins it.
A house without a street hangs on its town or village, as `addr:place` does.
Each carries `registry_id`, the register's code and its id for the point,
`PRG:<id>`. The import writes them by it, in place, as it writes OSM's by
their objects: what the recalculation derived of one stays until it runs
again, its slugs of earlier packs are followed by it as an OSM house's are by
its object (`former_slugs`). Those OSM has now are merged into OSM's house,
which carries their ids in `osm.merged_registry_ids`, so that an old link to
one leads to it; those the register has no longer are removed, a row merged
into one of them a house again; and one a border clipped to the land since
leaves out stays. The postcodes it gave OSM's houses are taken back first and
given again, a newer register's where they changed, and its houses the
recalculation merged are houses again, for the next one to merge with the
postcode they give. Where the recalculation finds one house twice, OSM's row
stands for it, where OSM puts it, and with a postcode OSM's rows carry before
one a register gave.

Ryhti gives a point for each building of an address, 3.9 million points for
1.9 million addresses. An address is one house, at the point of its
buildings nearest their middle, and its id, `RYHTI:<hash>`, is made of its
municipality, postcode, number and its street's first name, so that it stays
as buildings come and go. Its street has a name in Finnish, in Swedish or in
both, and a house is paired by either; by its street and number, not its
town, since Ryhti's town is the post office's (`PORVOO`), where OSM's address
names another (`Borgå`) or none. A house of a street OSM has no name for is
added named in both, `Kirkkotie / Kyrkvägen`, in its post office's town.

swisstopo's directory gives a point for each address, and its federal id,
the EGAID, which stays as its street is renamed: `SWISSTOPO:<EGAID in hex>`,
Liechtenstein's `SWISSTOPO-LI:`, in hex so that the eight characters a slug
takes of it tell every one apart. Only a real address with a number of its
own is added: not one planned (51,162 in Switzerland in December 2026), one
without a number (73,120), nor a sub-number, `31.1`, a building beside the
house of 31, nine in ten a shed or a garage (718,771). A house is paired by
its street and number, not its town, which is the post's (`3084 Wabern`,
`4153 Reinach BL`), and named in it, as OSM's addresses in Switzerland
mostly are; Liechtenstein's without the `FL` the post adds where a Swiss
town has the name too (`9493 Mauren FL`, OSM's `Mauren`). A street of a
municipality of two languages has both names, `Brüggstrasse / Route de
Brügg`, and a house is paired by either. A number keeps its dot in the
pairing: OSM's `3.1`, the shed beside the house of 3, is no `31`. The
recalculation, which tells a house repeated by its slug, where the dot is
not, still merges a house added into OSM's shed of its digits within 100 m
(`11` into `1.1`): 22 of the 341,415 in December 2026.

BEV's register is of a reference date, the Stichtag, twice a year, and gives
a point for each address, its id the address's code, `BEV:<ADRCD>`. Only a
house is added: not the address of a parcel, numbered by it (`GNR 480/3`,
17,553 of 2026-10-01), nor one beside another's number (`neben 1`, `vor 3`,
650), nor one with no number (`Parz.`, 1,792). A range is written as OSM
writes it, `12-14` for `12 - 14`. Its points are in the Gauss-Krüger zone of
their row, MGI's M28, M31 or M34, and read into MGI's Lambert of the whole
country, the same datum, to be paired in metres. A house is paired by its
street and number, not its town, and named in its Gemeinde, as 92% of the
houses OSM has of it are (62% name its Ortschaft, the village within, and
74% the post's town). Where a Gemeinde has two streets of one name, in two
of its villages, the register gives each the village's name beside it and
says where that is part of the address (`SZUSADRBEST`): the house is named
in the village there, `Hauptstraße 5` in `Neusiedl` and in `Limbach`, not
twice in the one Gemeinde. A village without streets has its name for a street,
`Unterpurkla 12`, which OSM names as an `addr:place` as often: a house of it
OSM has is found by its number within 50 m.

BeST is a register of each region, `BEST-VLG`, `BEST-WAL` and `BEST-BRU`,
each its own file and credit, whose ids are the address's in BeST, numbered
in each region apart. It has a row for each letter box of a house (`RDC`,
`0003`): 7.2 million rows for 4.6 million houses. A house is its row of no
box, or the first of its boxes where it has none; an address proposed,
retired or rejected is left out, and so is one at Lambert 2008's origin,
130,462 of Wallonia's in December 2026, which have no position. A house is
paired by its street and number, not its town, and named as OSM names each
region's streets: in Dutch in Flanders; in French in Wallonia, and in
German in the German-speaking Community's nine municipalities; in Brussels
in both, `Rue Laneau - Laneaustraat`, and paired by either. Its town is its
municipality's in Flanders, where OSM's houses name one (a quarter do); the
post's in Wallonia, the municipality's section (`Jambes` of Namur), as OSM's
do, and the municipality's German name in the German-speaking Community
(`Sankt Vith`, not `Saint-Vith`), whose sections BeST does not give; in
Brussels the commune's, in both languages where they differ. A house of
letter boxes alone takes the least id of them, whatever the file's order.
Each region's register is paired with all of OSM's houses in Belgium, not
only its own region's: at a regional border a house OSM lacks can be taken
for a neighbouring region's house of the same street and number, and not
added. Measured in December 2026 that was 96 houses of 4.6 million
(Flanders 61, Wallonia 29, Brussels 6), against 606,665 added; pairing
inside each region's border alone would instead add twice the houses that
lie on it.

The register is downloaded into `LOCATIONS_DATA_DIR/registries/` with the
extract, before the extract is read, and like it again only with
`--update`; and opened, to see its layer and its fields are there, so that
one that cannot be read stops the import, or `locations_update`, before its
hours and not after. Its points are read from a copy `unzip` unpacks beside
the zip for the while, and removes after: GUGiK packs Poland's with
Deflate64, which GDAL unpacks slowly, and the 8.6 million points took about
14 minutes from the zip and 2 from the copy, which takes a minute and 7.3 GB
of disk. Without `unzip`, where the disk would keep less than 5 GB beside
the copy, or where it fails, they are read from the zip. A copy a step
killed leaves, whose lock no step holds, is removed by the next. Its
temporary tables take a gigabyte of PostgreSQL's memory where the session
has had none before, which the session keeps to its end: the step closes
it after, unless it runs inside its caller's transaction.
Ryhti's file, a gzip of 350 MB Syke makes each morning, is read as it is,
and so is swisstopo's, a zip of one CSV (137 MB for Switzerland), BEV's,
a zip of its tables (113 MB), and each of BeST's (153 MB for Flanders), in
about a minute each. A point with no
position is left out, and counted, as is one of Ryhti's with no number or
street, one of swisstopo's planned, without a number or of a sub-number,
one of BEV's of a parcel or beside another's number, and one of BeST's not
current or a letter box of a house. The date of the data
the import read, PRG's and swisstopo's in their zips, BEV's reference date
in its `Aktualitaetsstand.txt` and Ryhti's in its gzip, is noted in the database
with the addresses
(`RegistryEdition`), and an index built of them carries it into its
snapshot, for the pack's `NOTICE` (see
[The data's licence](packs.md#the-datas-licence)). A download of Ryhti is
unpacked whole, which checks its length and CRC, and its first points read,
before it replaces the file that worked: Syke publishes no checksum, nor
does swisstopo, whose zip is unpacked whole so too, and its first points
read in LV95, where a file in LV03 would put every house outside the
country; nor does BEV, whose zip is unpacked whole too, its tables read
whole as text and its first points in a zone of MGI. A BEV file whose
reference date cannot be told is imported with none noted, and makes no
pack: its credit is the date; a download of one does not replace the file
before it. Nor does BOSA publish a checksum: a download of BeST is unpacked
whole and read as text, and a point with a position read in Lambert 2008,
where a file in Lambert 72 would put every house outside the country.
Wallonia's credit carries the date of its data, BeST's of the file: one
whose zip does not say it makes no pack, as BEV's, and a download of one
does not replace the file before it. A
register of which no point is read at all is a file that cannot be read as
it was, not one with no houses: what it added before is kept as it was.
`LOCATIONS_REGISTRY_ADDRESSES = False` leaves every register out;
`locations_add_registry_addresses <country>` adds a country's to a database
already imported, before its recalculation.

How addresses are searched and ordered is in the [API](api.md#addresses).

## Population

Where neither the border nor its point has a population, the place takes its
Wikidata item's. OSM's own figure is never replaced. A third of Belgium's
municipalities have no population in OSM, and so do 234 of Britain's 564 towns
of 20,000 and 174 of Germany's 671. Sized by area alone, Tielt (20,500 people)
came after Tielt-Winge (11,568) when "Tielt" was typed.

The item comes from the `wikidata` tag: the border's own, or its point's when
the point is the same place. `locations_recalculate_all` asks Wikidata for the
items of the places and districts that have no population, in its first steps,
before any slug is given, because a slug goes to the larger of the namesakes.

The figure taken is the item's preferred one, or its latest. Divisions keep
what OSM gives them. An item named by several rows counts only for the one
bordered place among them: the municipality, when its village carries the same
item. Otherwise a hamlet tagged with its commune's item would take the whole
commune's people. `population_source` says `wikidata` where a figure came from
there.

The answers are kept for a month in `wikidata-population.json` under
`LOCATIONS_CACHE_DIR`. With no answer at all, offline or with the service down,
the step leaves population as OSM has it. `LOCATIONS_WIKIDATA_POPULATION =
False` turns the step off.

A population OSM writes in groups of three, "253 314" or "1,234,567", is read
as the number; anything else that is not a number is no population at all.

## Localized names

OSM carries translations as `name:<lang>`, and this package keeps them in
`names`, a JSON object keyed by language: `{"pl": "Niemcy", "en": "Germany"}`.
Anything without a translation keeps the name OSM stored, which is most
things: coverage runs opposite to row count. A country relation carries
200–270 translations and a voivodeship about 95, while 7–10% of places and
0.5% of streets have any at all — so the rows people most want translated are
the ones that carry translations.

`name:genitive` is not a language. It is the most common `name:*` tag in the
Polish extract at 49,118 occurrences, ahead of every real one, and
`name:prefix`, `name:adjective` and `name:etymology` sit in the same
namespace; they are filtered out before anything is stored.

A town's border often names a node as its label or seat, and for a town that
node is the town, with the names mappers gave it: München's point has 95, its
border 28, and `name:pl` only on the point. The border takes the translations
it lacks, so "Monachium" finds München. Where the point's own name is written
otherwise -- "Schwarzenbach an der Saale" on the border "Schwarzenbach
a.d.Saale" -- it is kept as `names['und']`: a name and no translation, found
like the others and never shown for a language. A node that is another place
-- Raisdorf, the seat of Schwentinental -- is not folded in at all; it stays a
place of its own (`utils/same_place.py`). A border with no population of its
own still takes its seat's, when the seat is inside it: a municipality has at
least the people of the town it sits in. Greece's dimoi are named in the
genitive, "Δήμος Θεσσαλονίκης" for Θεσσαλονίκη, and without it they had none.

Translations are stored but not indexed field-by-field — a mapping field per
language would be 375 of them — and one `names_all` field makes them all
searchable, so "niemcy" finds Deutschland. Where a name is written in another
script the index adds it in Latin letters as `names['und-Latn']` (see
[Latin letters](api.md#latin-letters)). Slugs stay monolingual: they are
identifiers, not labels.

## Slugs

Slugs are public — places are served as subdomains — so duplicates are resolved
by *where a thing is* rather than by appending an opaque OSM id:

```
station-road-ramsey        street, qualified by its place
station-road-port-erin
church-street-peel
nowa-wies-krakow           place, qualified by the nearest larger place
```

The largest of a set keeps the bare slug, so `douglas` stays `douglas` and only
its namesakes are qualified. "Largest" means population where OSM provides it
(it rarely does — 6 of 90 places on the Isle of Man, in September 2026) or its
Wikidata item does, and area otherwise. Rows flagged as merged always rank
last: they are duplicates the import already resolved, and they are not in the
search index, so they never take a readable slug from a live row.

The qualifier is appended with a plain hyphen and no connector word, because
"near", "bei" and "koło" would each be right in only one language, while the
qualifier itself is a local name.

The cascade differs by type — streets and place subareas use their parent place,
places use the nearest larger place within about 110 km, country subareas use
their country. A row in several places tries each, the largest first: a street
in Löberöd is `nygatan-eslovs-kommun`, or `nygatan-loberod` when another Nygatan
of Eslövs kommun took that. The OSM id remains as a last resort for what
geography cannot separate, such as two streets of the same name in the same
town. On the Isle of Man extract it was never needed: all 2008 streets got a
readable slug.

An address's slug is derived from its street's slug and its number, or its
settlement's where it has no street; houses that come out with the same one
are told apart [below](#houses-that-shared-a-slug).

Slugs are made by `locations_recalculate_slugs`, which `locations_recalculate_all`
runs a level at a time, from the country down.

### A slug is unique within a country, not across them

(Within the database it was built in: a country's, or for the United States a
state's, as each state is built and packed on its own.)

This is deliberate, and it is what lets each country's index be built,
published and replaced on its own: importing Denmark cannot rename a Polish
street and break a URL somebody has already published.

The price is that a slug does not identify a row globally. With several
countries loaded together, one can name more than one place. They are mostly
not real names: cycle trails called `jurassic-park` and `drop-zone`, and short
Danish-English villages like `dale` and `aller` (counts in
[Measurements](development.md#slugs)). Collisions grow with the square of the
country count and with linguistic proximity, so a Scandinavian set will see
more. The detail endpoint answers such a slug with 409 and the candidates
(see [the API](api.md#slugs)).

Within a country a slug is unique per type, not across types: the city of
Antwerpen and the province around it are both `antwerpen`.

### Houses that shared a slug

Houses that shared a slug — the same number twice on a street that runs
through two villages, or in a village numbered without streets — each have
one of their own, the slug they shared and something that tells them apart:
`ostergade-12-rudkobing`, `ostergade-12-bagenkop`; failing all else its OSM
id, and a house a register added its id there, `nowa-wies-14-prg-d7329c9b`,
which is the same in every build where a row's id is not. The index keeps the slug
they shared as `shared_slug`, and the detail endpoint answers it with 409 and
the houses as candidates.

### Slugs that move between packs

A namesake is qualified by where it is — a place by the nearest larger place —
and that moves when the places around it do: between two builds of Poland a
fortnight apart 15,715 of 105,194 places changed slug (December 2026),
`boza-wola-bramki` to `boza-wola` among them. A build given the slugs of the
pack it replaces keeps on every document, in `former_slugs`, each slug an
earlier pack gave the same OSM object — an address, the same object and house
number, or the register's id of a house a register added — and carries the
ones before forward, so a link is followed however
many packs ago it was made:

```bash
python manage.py locations_dump_slugs dist/slugs/pl-2026-12-12.jsonl.gz   # the pack loaded now
python manage.py locations_reindex --country poland --former-slugs dist/slugs/pl-2026-12-12.jsonl.gz
```

`scripts/country-db.sh` gives each build the latest dump of its country in
`dist/slugs` and writes the new one there. `locations_dump_pack`'s files hold
the places' and divisions' slugs too, and can be given as well. Packs built
before 0.4.22 have no `former_slugs`.

## Subdomain middleware

Optional. Resolves `<place-slug>.example.com` to a `Place`:

```python
MIDDLEWARE = ["django_osm_locations.middleware.PlaceSubdomainMiddleware", ...]
ROOT_URL = "example.com"
```

It looks the place up in PostGIS (`Place.objects`), so it needs the places'
rows in the database: on a site that serves only packs every place subdomain
is a 404.

It sets two attributes on every request:

- `request.subdomain` — the slug, `None` on the apex domain and on reserved
  subdomains, or `False` for a host that is not under `ROOT_URL`
- `request.place` — the matching `Place`, or `None`. Always set, so views can
  read it unconditionally.

Host parsing is driven by `ROOT_URL` rather than by counting dots, so
multi-part TLDs (`example.co.uk`), ports and reserved names all behave:

| Host (`ROOT_URL = example.com`) | Result |
|---|---|
| `krakow.example.com` | place `krakow` |
| `example.com` | apex, no place |
| `www.example.com` | apex (reserved) |
| `a.b.example.com` | not a place: 301 to `ROOT_URL` |
| `evil.com` | 301 to `ROOT_URL` |

Of the rows with one slug, a place not merged answers first: a merged
duplicate keeps its place's slug. Of namesakes left with one slug, two
countries in one database, the one that keeps the bare slug when slugs are
derived answers: population, then size. A slug only merged rows hold answers
with the first of them.

A subdomain that is no place's slug but one word and a number, the word a
place's slug, is redirected to that place's subdomain (`krakow-2` to
`krakow`, and an old slug by OSM id, `wieliczka-25986049`, to `wieliczka`);
anything else is a 404.

For local development point `ROOT_URL` at the dev host — `ROOT_URL =
"localhost:8000"` makes both `localhost:8000` and `krakow.localhost:8000` work.

Reserved subdomains default to `www`, `api`, `admin`, `static`, `media`,
`mail`; override with `LOCATIONS_RESERVED_SUBDOMAINS`.

### Old slugs

Slugs used to tell duplicates apart by their OSM id — `station-road-25986049`,
`wieliczka-1234567` — and links to those are in search engines. Optional, and
placed before the subdomain middleware so the 404 it raises reaches it:

```python
MIDDLEWARE = [
    "django_osm_locations.middleware.OldSlugRedirectMiddleware",
    "django_osm_locations.middleware.PlaceSubdomainMiddleware",
    ...
]
```

On a 404 it looks at the segments of the path shaped like a slug that are no
slugs of today's, whatever the project's URLs are, and answers 301 with the
slugs the locations have now. Only the last eight are asked about
(`LOCATIONS_OLD_SLUG_SEGMENTS`): each costs up to four searches over every
index, and every segment of a path of a thousand was asked. So an old slug
followed by more than seven other segments shaped like slugs -- words,
numbers, today's slugs -- is not redirected; a project with deeper URLs sets
more. The searches of one 404, the subdomain's too, are given five seconds
together (`LOCATIONS_OLD_SLUG_TIMEOUT`, a second at least), counted from
the first: a search is tried once a node, twice of one, on the next node
when one does not answer or answers 502-504 -- each try half of what is
left, the last all of it, half a second at least (less than nine tenths of
one left, all of it to one try) -- and a node that failed
is not asked again for 30 seconds: the process has one client. A try's
seconds bound its connecting and each read of the answer, not the whole
try, so a node slow at both can take twice them, and one that sends its
answer a little at a time -- a proxy that misbehaves so -- is bound by
nothing: the seconds are what the tries are given; a host's name is resolved by the
system, outside them -- give the cluster's nodes by address where its
resolver may hang. An answer in the cache needs no
cluster, and is given even after a search failed. A cluster that does not
answer in them leaves the 404 as it was, said in the log once a minute; one
that gave a search no answer in any try -- not reached, not answering in
time, answering 502-504, as one hung behind a load balancer does -- with
nearly all of a request's seconds is not asked by any 404 of that process
for the next 30 seconds (a few a second would hold every worker otherwise),
and so do three searches unanswered late in their requests' seconds within
half a minute, of half the 404s that searched in it at least -- a cluster
slow to answer, which answers a 404's first searches and not its later
ones, not one that stalled for a moment among hundreds -- while one such, and an answer of an
error, pause nothing. After a pause one 404 asks again, and the others of
the process look nothing up until it is answered or its seconds are spent:
on a threaded server each would wait them out, and hold a thread, after
every pause. A node marked dead is asked again after 30 seconds. The client of a 404 does not sniff. A path begun
`//`, which a browser would take for another site, is redirected as a path of
this one. A slug an earlier pack gave is followed by
`former_slugs`, whatever its shape. One shaped `<slug>-<number>` is followed
by the number: it is still on the location, or on the one it was merged into,
and the name in front of it says which object of that number it is. When the
object is gone from OSM, the name alone is looked for under the place of the
subdomain, and followed when one location fits. An old place slug as a
subdomain is resolved the same way, before the subdomain middleware falls
back to cutting the number off -- once the cluster said it is no old slug:
while the cluster is not asked (failing, or its process pausing the
lookups, or another 404 asking again after a pause) it is a 404, as the
bare slug may be a namesake, and a 301 to it is kept by browsers.

```python
from django_osm_locations.search.old_slugs import resolve_old_slug

resolve_old_slug("station-road-25986049")       # "station-road-ramsey"
resolve_old_slug("aleja-3-maja")                # None: a slug of today's
resolve_old_slug("boza-wola-bramki")            # "boza-wola"
```

A slug another location has now stays with it, and is not followed; two
locations that had one slug — a split — are followed only when one of them is
under the subdomain's place.

The resolver reads the indexes, not the database, so it works with nothing but
published packs. It needs the OpenSearch settings and Django's default cache,
in which it keeps each answer for `LOCATIONS_OLD_SLUG_CACHE_TIMEOUT` seconds, a
day by default, and one that found nothing for five minutes at most, so that a
scanner's junk does not fill the cache for a day. A segment longer than a
slug can be (255) is none. What it can
follow depends on what the pack carries: the OSM ids of merged rows (packs
built before 0.2.0 have none; `locations_repair_merged_ids <country>
<extract.osm.pbf>` reads them back from the extract, matched by name to where
each went) and `former_slugs` (from 0.4.22).
