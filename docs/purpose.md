# What it is for

django-osm-locations is a place search you run yourself. It answers what
hosted place APIs answer about countries, regions, towns and villages,
districts, streets and addresses: search as you type, a place and its border,
the address at a point. The answers come from OpenStreetMap's data, on your
own OpenSearch cluster.

It is meant to replace:

- **Google Maps Platform**: the Places API's Autocomplete and Place Details,
  where what is looked for is an address or a locality, and the Geocoding
  API.
- **Bing Maps for Enterprise**: Autosuggest and the Locations API. Microsoft
  has retired Bing Maps for free (Basic) accounts. Enterprise accounts end on
  June 30, 2028, and Microsoft moves them to Azure Maps.
- **Other hosted geocoders**, such as Azure Maps Search, Mapbox's Search and
  Geocoding APIs, and HERE Geocoding & Search, where what is asked for is a
  place or an address rather than a business.
- **Nominatim**, OpenStreetMap's own geocoder, for uses its public server's
  [usage policy](https://operations.osmfoundation.org/policies/nominatim/)
  rules out (see [below](#against-nominatims-public-server)).

It does not replace them for businesses and points of interest (see
[What it does not do](#what-it-does-not-do)).

## Endpoint by endpoint

| What is asked | Google Maps Platform | Bing Maps, Azure Maps | Nominatim | django-osm-locations |
|---|---|---|---|---|
| Suggestions as you type | Places Autocomplete | Autosuggest; Geocode Autocomplete | not on the public server | `GET /api/search/?q=floria&fields=suggest` |
| A place or an address from its text | Geocoding API; Text Search | Locations API; Forward Geocoding | `/search` | `GET /api/search/?q=Floriańska+1+Kraków` |
| One place, with its border | Place Details, with a viewport but no border | Azure Maps Get Polygon, from a point | `/lookup` with `polygon_geojson` | `GET /api/countries/polska/` |
| What is at a point | Geocoding API, reverse | Locations API by point; Reverse Geocoding | `/reverse` | `GET /api/reverse/?point=19.9420,50.0645` |

Search takes the filters that the hosted APIs offer as a location bias or a
restriction:

- `prefer=lon,lat` ranks nearer results higher.
- `near=lon,lat` with `radius`, and `bbox`, keep only results inside the area.
- `within=polska` keeps only what lies inside that ancestor.
- `type` keeps only the types named.
- `lang=pl` gives names in that language, the ancestors' names included.

[The REST API](api.md) describes every parameter, the responses, and how a
search is answered: prefixes, missing diacritics (`krakow` finds Kraków),
typos (`Warszwa` finds Warszawa), and house numbers with postcodes.

Where Google gives a `place_id`, a location here has its type and its slug,
as in `/api/streets/dale/?within=polska`. A slug is unique within one country
and type, not across countries, and in the United States only within a
state. A slug that two of them share is answered with 409 and its candidates,
with several countries loaded or with only the United States. `within`, an
ancestor's slug, chooses between them: the country's, or for a US location
the state's, from `ancestry_slugs`, which `fields=suggest` leaves out (see
[Slugs](api.md#slugs)). A country, or a state asked for by its own slug,
needs no `within`, as a location is not its own ancestor.

A slug is not an id for good, though. A namesake's slug can change from one
pack to the next: between two builds of Poland in December 2026, 15,715 of
its 105,194 places changed slug. A slug that moved may now be another
location's, and a link to it then answers with that one. Only a slug no
location holds any more is redirected. In packs built with 0.4.22 or later
from the slugs of the pack before, each document keeps the slugs that earlier
packs gave it in `former_slugs`, and the optional old-slug middleware answers
a link to one of them with a 301 (see
[Slugs that move between packs](data-model.md#slugs-that-move-between-packs)
and [What an older pack lacks](packs.md#what-an-older-pack-lacks)). A
reference kept across packs stores the location's `osm` ids beside its slug,
to check against what comes back.

## Why run it yourself

- **No price per request, and no quota.** What it costs is the cluster it
  runs on. The [pack index](https://github.com/lechup/django-osm-locations/releases/tag/packs)
  gives each country's size.
- **The answers are yours to keep.** OpenStreetMap's data is under the
  [Open Database License](https://www.openstreetmap.org/copyright). You may
  store it for as long as you like and show it on any map, crediting
  "© OpenStreetMap contributors". A changed database that you make public
  carries the licence's share-alike terms (see the
  [README](../README.md#license)). Google's terms for the Places API, by
  contrast, let latitude and longitude be cached for at most 30 days.
  Outside the European Economic Area they forbid using its content with a
  non-Google map
  ([Service Specific Terms](https://cloud.google.com/maps-platform/terms/maps-service-terms)).
  For customers billed in the EEA, latitude, longitude and `place_id` may be
  used with any map, and the rest of the content with none
  ([EEA Service Specific Terms](https://cloud.google.com/terms/maps-platform/eea/maps-service-terms)).
  Both are quoted as of December 2026.
- **What users type stays on your servers.** A hosted API receives every
  query, and with search as you type that means every keystroke.
- **Answer times are your network's.** On GitHub's runner, the
  [`pack-check`](packs.md#on-githubs-runner) workflow measured a search p95
  of 27 to 55 ms for Liechtenstein and about 130 to 145 ms for Germany,
  whose index holds 20 million addresses (December 2026).
- **Nothing to import.** A published pack is a country's index, already
  built and checked. It is restored into the cluster with no OSM extract, no
  import and no rows in PostGIS, though the Django project still needs its
  PostGIS database (see the [README](../README.md#requirements)). Germany's
  took about half an hour (November 2026). Several
  packs loaded together are searched as one.

### Against Nominatim's public server

The [usage policy](https://operations.osmfoundation.org/policies/nominatim/)
of Nominatim's public server sets these limits:

- Search as you type is not allowed: auto-complete "is not yet supported by
  Nominatim and you must not implement such a service on the client side
  using the API".
- The maximum is one request a second per application.
- Bulk geocoding of larger amounts of data is not encouraged.

For more, the policy points to commercial providers, or to running
Nominatim on your own server, which means importing OSM data into its
database first. django-osm-locations does the import once for each country
and publishes the index built from it, so a server only restores the index.

## What it does not do

- **Businesses and points of interest.** There are no shops, restaurants or
  hotels, and no opening hours, phone numbers, ratings, reviews or photos,
  all of which much of the Places API is about. The index holds countries,
  their regions, places (cities, towns and villages), districts, streets and
  addresses.
- **Maps, routes, directions, distances and time zones.**
- **Today's edits.** A pack is as fresh as the extracts it was built from.
  The date in its name is the day it was built, and its data is no newer
  than that. Edits made since the extracts were downloaded are not in it
  until a newer pack replaces it.
- **Every country.** Only the countries in the
  [pack index](https://github.com/lechup/django-osm-locations/releases/tag/packs)
  have packs. Another country can be built from its extract where an
  importer exists for it (see [Building a country](building.md#supported-countries)).
- **More than OpenStreetMap has.** Addresses are as complete as the
  country's mapping, which ranges from nearly every house in some countries
  to few in others. House numbers are the mapped ones, not interpolated
  between them.
