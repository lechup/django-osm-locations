"""
Read-only API served from OpenSearch.

PostGIS remains the source of truth, but nothing here queries it: the index
carries the geometry as well as the searchable fields, so a request is one
OpenSearch round trip.
"""
from django.utils.cache import patch_vary_headers
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from ..search.client import get_client, get_index_prefix
from ..search.indexes import INDEXES
from ..utils.shared_slugs import SHARED_SLUG
from .localize import translate
from .queries import (
    QueryError, build_body, exclude_types, folded_forms, found_as_typed, fuzzy_words, parse_fields,
    TYPED_WHOLE_SOURCE, parse_types, parse_within, postcode_alone, postcode_or_name, read_query,
    typed_whole, without_addresses_too_early,
)
from .reverse import IndexFailed, TooMuchToRead, look_up, parse_radius, parse_reverse_point
from .street_words import asked_languages


def add_path(hit):
    """
    The hit's ancestry and its own name as one readable path.

    ancestry keeps every level separately, which is what filtering needs -- a
    city with county rights is a county, a commune and a place, three entities
    with three slugs that all happen to be called Żory. Printed as they are
    that reads "Polska › śląskie › Żory › Żory › Żory › Rogoźna", so the path
    collapses a name repeated by the next level. Only the display: ancestry
    and ancestry_slugs are left exactly as they were.
    """
    path = []
    for name in [entry.get('name') for entry in hit.get('ancestry') or []] + [hit.get('name')]:
        if name and (not path or path[-1] != name):
            path.append(name)
    hit['path'] = path
    return hit


def format_hit(hit):
    """
    One OpenSearch hit as an API result.

    Without ``id``: it is the row's primary key in the database the country
    was built in, and each country is built in a database of its own, so two
    countries hand out the same ids. A location is identified by its type, its
    country and its slug -- unique together, and what the detail endpoint
    looks it up by. The index keeps ``id`` as the document key.
    """
    source = dict(hit.get('_source') or {})
    source.pop('id', None)
    source['score'] = hit.get('_score')
    return source


def add_country(hit):
    """
    The slug of the country a hit is in: with its type and slug, what names it.

    Its own slug for a country. Asked for with ``fields``, where the ancestry
    it is read from is usually left out.
    """
    if hit.get('type') == 'countries':
        hit['country'] = hit.get('slug')
        return hit
    hit['country'] = next((entry.get('slug') for entry in hit.get('ancestry') or []
                           if entry.get('level') == 'country'), None)
    return hit


def only_fields(hit, fields):
    """``hit`` with the fields asked for, in that order."""
    return {name: hit.get(name) for name in fields}


def total_of(result):
    total = result.get('hits', {}).get('total', {})
    return total.get('value', 0) if isinstance(total, dict) else int(total or 0)


def format_response(result, page, page_size):
    hits = result.get('hits', {}).get('hits', [])
    payload = {
        'total': total_of(result),
        'page': page,
        'page_size': page_size,
        'results': [format_hit(hit) for hit in hits],
    }
    if result.get('timed_out'):
        # what was found in the time allowed, and not all there is
        payload['timed_out'] = True
    return payload


#: With this many hits or fewer, the strict stage is followed by the one for
#: typos. None is the plain case -- "Warszwa" is the start of nothing -- but a
#: misspelt name is often the start of some other: "Szczecn" of the village
#: Szczecno and so of the eleven things in it, "Hambrug" of a street called
#: Hambrüggeweg, and that was all the answer there was.
FEW_HITS = 20


class SearchView(APIView):
    """
    Search across every location type, or a subset of them.

    Parameters:

    * ``q`` -- free text, prefix matched against the name and ancestry. When
      few results have every word as typed, and the best of them only as
      the start of another word, those that have a word misspelt are ranked
      among them -- "Warszwa" finds Warszawa -- addresses aside. When
      nothing has the words as typed, ae, oe, ue and aa are read as the
      letters they are typed for: "Aeulestrasse" finds Äulestrasse. With
      one or two letters and no digit, addresses are not searched unless
      they are all that is asked for. A postcode alone -- "31-019",
      "10115", "SW1A 1AA" -- finds what carries it: the towns, districts
      and streets whose houses do, and the houses; where nothing does, it
      is looked for in names as before.
    * ``type`` -- comma separated: countries, country-subareas, places,
      place-subareas, streets, addresses
    * ``exclude_type`` -- comma separated, the types to leave out:
      ``exclude_type=addresses`` suggests streets and places while a name is
      being typed, and a street's houses are then
      ``/addresses/?within=<street slug>&q=<number>``
    * ``within`` -- comma separated ancestor slugs, e.g. ``within=douglas``;
      ``places:antwerpen`` for the city alone, where the province around it
      has the same slug
    * ``postcode`` -- comma separated: only what carries one of them, a
      house as its own and a street, a place or a district as one of its
      houses'; ``postcode=31-019&type=streets``
    * ``bbox`` -- ``minlon,minlat,maxlon,maxlat``
    * ``near`` + ``radius`` -- ``near=-4.48,54.15&radius=5km``
    * ``prefer`` -- ``prefer=19.94,50.06``: a point, lon,lat, the results
      nearer to which rank higher. Nothing is left out for being far, as
      ``near`` leaves it: of two streets of one name the nearer comes first,
      and a city typed from the other end of the country is still the city.
    * ``fields`` -- ``fields=suggest`` answers with type, slug, name, path,
      country, center, bbox and score, an eighth of a whole result; or a
      list of the fields wanted, ``fields=name,slug,center``
    * ``order`` -- ``relevance`` (default with ``q``), ``name``, ``size``, or
      ``number`` -- house numbers in walking order, 1, 2, 3, 3 B, 10, 12a;
      the default for a request that is only addresses
    * ``geometry=true`` -- include the full geometry in each result
    * ``lang`` -- return names in this language where OSM has one, e.g.
      ``lang=pl`` for Niemcy rather than Deutschland. Ancestry is translated
      too, and anything untranslated keeps the name OSM stored. The language
      also chooses the word for a street that ``q`` may carry and a name may
      not -- "ulica" in Polish and Croatian -- which is skipped; without
      ``lang`` the languages of the Accept-Language header choose it, and
      without either the words of every language are skipped. "ul." is
      skipped in any language. See ``street_words.SKIPPED_BY_LANGUAGE``.
    * ``page``, ``page_size``
    """

    location_types = None

    def get(self, request):
        response = self.answer(request)
        # the street words skipped depend on the languages of the request
        patch_vary_headers(response, ['Accept-Language'])
        return response

    def answer(self, request):
        params = request.query_params
        languages = asked_languages(params.get('lang'), request.META.get('HTTP_ACCEPT_LANGUAGE'))
        try:
            names = exclude_types(self.location_types or parse_types(params.get('type')),
                                  params.get('exclude_type'))
            names = without_addresses_too_early(names, params.get('q'))
            body, page, page_size = build_body(params, names, languages=languages)
            by_postcode = (build_body(params, names, languages=languages, by_postcode=True)[0]
                           if postcode_alone(params.get('q')) else None)
        except QueryError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        prefix = get_index_prefix()
        aliases = [INDEXES[name].alias(prefix) for name in names]

        search_kwargs = {}
        if len(aliases) > 1:
            # Each index computes term statistics over its own documents, so a
            # score from the places index is not comparable with one from the
            # much larger streets index -- searching "peel" returned five Peel
            # Roads and not the town. dfs_query_then_fetch gathers global term
            # statistics first, at the cost of one extra round trip. Only worth
            # it when more than one index is involved.
            search_kwargs['search_type'] = 'dfs_query_then_fetch'

        client = get_client()
        result = named = None
        if by_postcode and postcode_or_name(params['q']):
            # Digits alone are as often a house number asked of a street, a
            # year in a street's name or the start of an address being typed:
            # "1600" is Pennsylvania Avenue's before it is Fredrikstad's; and
            # A-7052 is a road of Andalusia before it is Müllendorf's. Asked
            # both ways at once, and a postcode only where no name has them
            # whole: the name search finds D-10115 in a house numbered 10115
            # in Dallas, by d and 10115, and L-1420 in Łącko 1420.
            asked = [
                dict(search_kwargs, index=','.join(aliases), ignore_unavailable=True), body,
                {'index': ','.join(aliases), 'ignore_unavailable': True}, by_postcode,
            ]
            if body.get('from'):
                # decided by the first name hit of the first page, so that
                # every page decides alike
                probe = dict(body, size=1, _source=TYPED_WHOLE_SOURCE)
                probe['from'] = 0
                asked += [dict(search_kwargs, index=','.join(aliases), ignore_unavailable=True), probe]
            answers = client.msearch(body=asked).get('responses') or []
            named, coded = (answers + [{}, {}])[:2]
            first = answers[2] if len(answers) > 2 else named
            named = None if 'error' in named else named
            top = ((first.get('hits') or {}).get('hits') or [{}])[0].get('_source') or {}
            has_them = named is not None and 'error' not in first and typed_whole(params['q'], top)
            if not has_them and 'error' not in coded and total_of(coded):
                result = coded
        elif by_postcode:
            # a postcode alone: what carries it, as a postcode is no name. Its
            # score is no text's, so no term statistics are gathered for it.
            result = client.search(
                index=','.join(aliases),
                body=by_postcode,
                ignore_unavailable=True,
            )
            if not total_of(result):
                # nothing does: as before, by name
                result = None
        if result is None:
            result, page, page_size = self.by_name(client, body, params, names, aliases, page, page_size,
                                                   search_kwargs, languages, named)
        payload = format_response(result, page, page_size)

        language = (params.get('lang') or '').strip()
        if language:
            # each hit's ancestors as its own pack names them: its _index
            translate(client, payload.get('results', []),
                      [hit.get('_index') for hit in result.get('hits', {}).get('hits', [])], language, prefix)
        # after the language, so the path is in it too
        for hit in payload.get('results', []):
            add_path(hit)
        fields = parse_fields(params.get('fields'))
        if fields is not None:
            payload['results'] = [only_fields(add_country(hit), fields)
                                  for hit in payload['results']]
        return Response(payload)

    def by_name(self, client, body, params, names, aliases, page, page_size, search_kwargs, languages,
                first=None):
        """
        ``q`` looked for in names, stage by stage, from every word as typed
        to any of them: ``(result, page, page_size)``. ``first``: the
        answer of ``body``, where it was asked already.
        """
        result = first if first is not None else client.search(
            index=','.join(aliases),
            body=body,
            ignore_unavailable=True,
            **search_kwargs
        )
        relaxed = False
        if params.get('q') and not total_of(result) and read_query(params['q'], languages).relaxed:
            # nothing has Osiedle, Aleja or Plac with the rest: without it
            relaxed = True
            body, page, page_size = build_body(params, names, relaxed=True, languages=languages)
            result = client.search(
                index=','.join(aliases),
                body=body,
                ignore_unavailable=True,
                **search_kwargs
            )
        if params.get('q') and not total_of(result):
            # nothing has the words as typed: "Aeulestrasse" may be
            # Äulestrasse typed without an ä
            result, params = self.folded(client, result, params, names, aliases, page, search_kwargs,
                                         relaxed, languages)
        result = self.with_typos(client, result, params, names, aliases, page, page_size,
                                 search_kwargs, relaxed, languages)
        if params.get('q') and not result.get('hits', {}).get('hits') and page == 1:
            # nothing has every word: a typo, or a word the data does not
            # know -- answer with what has any of them, as before
            body, page, page_size = build_body(params, names, strict=False, languages=languages)
            result = client.search(
                index=','.join(aliases),
                body=body,
                ignore_unavailable=True,
                **search_kwargs
            )
        return result, page, page_size

    @staticmethod
    def folded(client, result, params, names, aliases, page, search_kwargs, relaxed=False, languages=None):
        """
        ``result`` and ``params``, or the answer of a form of the query with
        letters typed as two folded, and the params asking it, as if typed
        so -- the typo stage, the whole names and the halving of a division
        read that form after; see folded_forms.

        All the forms in one request. Of those that find anything, the first,
        the fewest folded, whose best hit has the words whole, as
        found_as_typed reads it: "Laso" is the start of Lasocin, and "Laeso"
        is Læsø whole. None other: "Coeurr" is Coeur mistyped, and folded the
        start of Courrières -- the typo stage reads the query as typed.
        """
        forms = folded_forms(params.get('q'))
        if not forms:
            return result, params
        asked = [dict(params.items(), q=form) for form in forms]
        lines = []
        for one in asked:
            # the same choice on every page: by the first hit of the first
            body, _, _ = build_body(dict(one, page=1, page_size=1) if page > 1 else one, names,
                                    relaxed=relaxed, languages=languages)
            lines.extend([dict(search_kwargs, index=','.join(aliases), ignore_unavailable=True), body])
        chosen = None
        for one, answer in zip(asked, client.msearch(body=lines).get('responses') or []):
            hits = (answer.get('hits') or {}).get('hits') or []
            if 'error' not in answer and hits and found_as_typed(one['q'], hits[0].get('_source') or {}, languages):
                chosen = (one, answer)
                break
        if chosen is None:
            return result, params
        one, answer = chosen
        if page > 1:
            body, _, _ = build_body(one, names, relaxed=relaxed, languages=languages)
            answer = client.search(index=','.join(aliases), body=body, ignore_unavailable=True, **search_kwargs)
        return answer, one

    @staticmethod
    def with_typos(client, result, params, names, aliases, page, page_size, search_kwargs,
                   relaxed=False, languages=None):
        """
        ``result``, or the answer of the typo stage where that has more.

        Asked only when few have every word as typed, and the first of those
        does not have them whole: "Marszałkowska Warszawa" is one street and
        no typo, and is not searched twice.
        """
        q = params.get('q')
        if not q or total_of(result) > FEW_HITS or names == ['addresses'] or not fuzzy_words(q, languages):
            return result
        first = result
        if page > 1 and total_of(result):
            # the same decision on every page: by the first hit of the first
            body, _, _ = build_body(dict(params.items(), page=1, page_size=1), names,
                                    relaxed=relaxed, languages=languages)
            first = client.search(index=','.join(aliases), body=body,
                                  ignore_unavailable=True, **search_kwargs)
        top = first.get('hits', {}).get('hits') or []
        if top and found_as_typed(q, top[0].get('_source') or {}, languages):
            return result
        body, _, _ = build_body(params, names, fuzzy=True, relaxed=True, languages=languages)
        found = client.search(index=','.join(aliases), body=body,
                              ignore_unavailable=True, **search_kwargs)
        return found if total_of(found) > total_of(result) else result


def type_view(name):
    """A SearchView pinned to one location type."""
    return type(
        '{}SearchView'.format(name.title().replace('-', '')),
        (SearchView,),
        {'location_types': [name], '__doc__': SearchView.__doc__},
    )


class ReverseView(APIView):
    """
    What is at a point: reverse geocoding.

    The nearest address within ``radius``; where there is none, the nearest
    street whose line passes within it; where there is none of those either,
    the smallest place whose border holds the point, or the nearest place, by
    its border or its point -- so long as the point is in a country, or a
    division of one, at all. See ``reverse`` for why each.

    The result is a search result, with two more fields:

    * ``distance_m`` -- metres from the point to the address, to the nearest
      point of the street's line, to the place's border, 0 inside it, or to
      its centre where it is drawn as a point
    * ``accuracy_m`` -- metres the answer is sure to: for an address its
      distance, and ``"Unknown"`` for a street or a place

    Parameters:

    * ``point`` -- ``point=19.9420,50.0645``: lon,lat, as ``near`` and
      ``prefer`` take it
    * ``radius`` -- ``radius=50m``: how far an address or a street may be,
      100m when not given, at most 1km; ``0.5km`` and ``250``, in metres, too
    * ``fields``, ``geometry``, ``lang`` -- as for search

    ``"partial": true`` where some shards failed: the answer is what the
    others found. 503 where a search failed outright or ran out of time, or a
    box held more than is read: what failed may have been what is there.
    """

    def get(self, request):
        params = request.query_params
        try:
            lon, lat = parse_reverse_point(params.get('point'))
            metres = parse_radius(params.get('radius'))
            fields = parse_fields(params.get('fields'))
        except QueryError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        if fields is not None:
            # sorted by distance, not scored: there is no score to answer with
            fields = [name for name in fields if name != 'score']
        include_geometry = str(params.get('geometry', '')).lower() in ('1', 'true', 'yes')

        prefix = get_index_prefix()
        aliases = {name: index.alias(prefix) for name, index in INDEXES.items()}
        client = get_client()
        partial = []
        try:
            found = look_up(client, aliases, lon, lat, metres, fields, include_geometry, partial=partial)
        except TooMuchToRead as exc:
            return Response({'detail': 'Too much to read for an answer: {}.'.format(exc)},
                            status=status.HTTP_503_SERVICE_UNAVAILABLE)
        except IndexFailed:
            # what failed to answer may have been what is there
            return Response({'detail': 'The index failed to answer part of the look-up; try again.'},
                            status=status.HTTP_503_SERVICE_UNAVAILABLE)

        results = []
        for hit, distance, accuracy in found:
            result = format_hit(hit)
            result.pop('score', None)
            results.append(result)
        language = (params.get('lang') or '').strip()
        if language:
            translate(client, results, [hit.get('_index') for hit, _, _ in found], language, prefix)
        for result in results:
            add_path(result)
        if fields is not None:
            results = [only_fields(add_country(result), fields) for result in results]
        for result, (_, distance, accuracy) in zip(results, found):
            result['distance_m'] = round(distance, 1)
            result['accuracy_m'] = accuracy if isinstance(accuracy, str) else round(accuracy, 1)
        payload = {'total': len(results), 'results': results}
        if partial:
            # what the shards that answered found: one of another country
            # failing should not take this one's answer with it
            payload['partial'] = True
        return Response(payload)


class DetailView(APIView):
    """
    One location by slug, with its full geometry.

    Slugs are unique per type *within a country*, not across the world. That
    is what lets each country's index be built and published on its own --
    adding Denmark cannot rename a Polish street -- and it means that with
    several countries loaded, a slug can name more than one place. Measured
    across Poland, Britain and Denmark that is 60 slugs: mostly cycle trails
    called "jurassic-park" and short Danish-English villages like "dale".

    Where it happens, say so rather than pick one. ``?within=<ancestor slug>``
    narrows it, the same parameter search uses.

    Parameters:

    * ``within`` -- an ancestor slug, e.g. ``within=polska``, to choose
      between countries when a slug is ambiguous; ``places:antwerpen`` for
      the city when the province has its slug too
    * ``lang`` -- return names in this language where OSM has one
    """

    #: Enough to tell the caller which is which without fetching everything.
    AMBIGUITY_LIMIT = 10

    def get(self, request, location_type, slug):
        if location_type not in INDEXES:
            return Response(
                {'detail': 'Unknown type: {}. Known types: {}'.format(
                    location_type, ', '.join(sorted(INDEXES)))},
                status=status.HTTP_404_NOT_FOUND,
            )

        alias = INDEXES[location_type].alias(get_index_prefix())
        try:
            within = parse_within(request.query_params.get('within'))
        except QueryError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        must = [{'term': {'slug': slug}}] + within

        client = get_client()
        result = client.search(
            index=alias,
            # one more than we can serve, so more than one is visible rather
            # than silently truncated to the first
            body={'query': {'bool': {'filter': must}}, 'size': self.AMBIGUITY_LIMIT},
            ignore_unavailable=True,
        )
        hits = result.get('hits', {}).get('hits', [])
        if not hits and location_type == 'addresses':
            # houses that shared this slug and have one each now: named, as
            # they were when they shared it -- see utils.shared_slugs
            hits = client.search(
                index=alias,
                body={'query': {'bool': {'filter': [{'term': {SHARED_SLUG: slug}}] + within}},
                      'size': self.AMBIGUITY_LIMIT},
                ignore_unavailable=True,
            ).get('hits', {}).get('hits', [])
        if not hits:
            return Response({'detail': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)
        if len(hits) > 1:
            return self._ambiguous(slug, hits)

        payload = format_hit(hits[0])
        language = (request.query_params.get('lang') or '').strip()
        if language:
            translate(client, [payload], [hits[0].get('_index')], language, get_index_prefix())
        return Response(add_path(payload))

    def _ambiguous(self, slug, hits):
        """
        Several rows answer to this slug, so name them instead of guessing.

        Taking the first was what this did, and with one country loaded it was
        safe because slugs were unique. Across countries the winner depends on
        the order shards come back in, which is not a decision anyone made.
        """
        candidates = []
        for hit in hits:
            source = hit.get('_source') or {}
            candidates.append({
                'slug': source.get('slug'),
                'name': source.get('name'),
                'ancestry_slugs': source.get('ancestry_slugs') or [],
            })
        if all(candidate['slug'] != slug for candidate in candidates):
            detail = ('{} houses shared the slug {!r}, and each has one of its own now: '
                      'see the candidates.'.format(len(hits), slug))
        else:
            detail = ('{} locations share the slug {!r}. A slug is unique within '
                      'a country, not across them; add ?within=<ancestor slug> '
                      'to choose.'.format(len(hits), slug))
        return Response({'detail': detail, 'candidates': candidates},
                        status=status.HTTP_409_CONFLICT)
