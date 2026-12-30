from django.conf import settings
from django.db.models import F
from django.http import Http404, HttpResponsePermanentRedirect
from django.utils.encoding import iri_to_uri
from django.utils.http import escape_leading_slashes

from .conf import get_old_slug_segments, get_reserved_subdomains, old_slug_redirects
from .models import Place

#: Which of the rows with one slug answers: the one that keeps the bare slug
#: when slugs are derived (locations_recalculate_slugs._rank), so London,
#: England before London, Ontario, in a database holding both countries.
RANK = (F('is_merged').asc(), F('population').desc(nulls_last=True), '-area', 'pk')


class PlaceSubdomainMiddleware:
    """
    Resolve ``<place-slug>.example.com`` to a ``Place``.

    Sets on every request:

    * ``request.subdomain`` -- the slug, ``None`` on the apex domain (and on
      reserved subdomains such as ``www``), or ``False`` for a host that does
      not belong to ``settings.ROOT_URL`` at all.
    * ``request.place`` -- the matching ``Place``, or ``None``. Always set, so
      views can read it unconditionally.

    ``ROOT_URL`` drives the parsing, so local development works by pointing it
    at the development host, e.g. ``ROOT_URL = 'localhost:8000'`` makes both
    ``localhost:8000`` and ``krakow.localhost:8000`` behave correctly.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.subdomain = self.get_subdomain_from_host(request)
        # Set unconditionally: views on the apex domain used to raise
        # AttributeError because this only existed on the subdomain branch.
        request.place = None
        request.META['HTTP_X_SUBDOMAIN'] = request.subdomain or ''

        if request.subdomain is False:
            return HttpResponsePermanentRedirect('{}://{}'.format(
                self.get_protocol(request),
                settings.ROOT_URL,
            ))

        if request.subdomain:
            redirect = self._resolve_place(request)
            if redirect is not None:
                return redirect

        response = self.get_response(request)
        if request.subdomain:
            response['X-Subdomain'] = request.subdomain
        return response

    def _resolve_place(self, request):
        """
        Attach the place for ``request.subdomain``.

        Returns a redirect response when the subdomain is a suffixed variant of
        a real place (``krakow-2`` -> ``krakow``), otherwise ``None``. Raises
        ``Http404`` when nothing matches.

        A place not merged answers before one merged: two rows with one slug
        -- a merged duplicate and its place -- were a MultipleObjectsReturned,
        a 500. Where only merged rows have the slug, the first answers itself,
        as before. Of namesakes with one slug, in two countries of one
        database, the one deriving slugs ranks first (``RANK``).
        """
        places = Place.objects.not_merged()
        try:
            request.place = places.filter(slug=request.subdomain).order_by(*RANK).first()
            if request.place is None:
                # merged, at a slug of its own: it answers itself, as it did.
                # A redirect to its survivor would be cached by browsers for a
                # merge a later pack may undo
                request.place = Place.objects.merged().filter(
                    slug=request.subdomain).order_by(*RANK).first()
            if request.place is None:
                raise Http404('No place {}'.format(request.subdomain))
        except Http404 as missing:
            if old_slug_redirects():
                # a place's old slug, wieliczka-<OSM id>, is that place first:
                # cutting the id off finds whichever Wieliczka has the bare slug
                from opensearchpy.exceptions import OpenSearchException

                from .search.old_slugs import Searches, resolve_old_slug, say_unanswered

                try:
                    new = resolve_old_slug(request.subdomain, types=['places'],
                                           client=Searches.of(request))
                except OpenSearchException as error:
                    # the 404, not a 500 -- nor the bare slug's namesake, by
                    # a 301 browsers keep, for a cluster that blinked
                    say_unanswered(request.subdomain, error)
                    raise missing from None
                if new:
                    return HttpResponsePermanentRedirect('{}://{}.{}{}'.format(
                        self.get_protocol(request), new, settings.ROOT_URL,
                        request.get_full_path()))
            # krakow-2, or wieliczka-25986049, an old slug by OSM id, goes to
            # the bare slug as it always did; milton-keynes is not Milton.
            # After more words than one, as before, nothing: nowa-wies-2 is no
            # one Nowa Wieś of hundreds
            parts = request.subdomain.split('-')
            if len(parts) == 2 and parts[0] and parts[1].isdigit():
                # any row of the bare slug, merged too: it answers there
                place = Place.objects.filter(slug=parts[0]).order_by(*RANK).first()
                if place is not None:
                    request.place = place
                    return HttpResponsePermanentRedirect('{}://{}.{}{}'.format(
                        self.get_protocol(request),
                        parts[0],
                        settings.ROOT_URL,
                        request.get_full_path(),
                    ))
            raise
        return None

    @staticmethod
    def get_subdomain_from_host(request):
        """
        Split the host against ``ROOT_URL`` instead of counting dots.

        Counting dots misread every host whose shape was not
        ``sub.domain.tld``: ``www`` became a place slug, ``example.co.uk`` was
        read as the subdomain ``example``, and single-label hosts such as
        ``localhost`` were redirected away.
        """
        host = request.get_host().split(':')[0].strip('.').lower()
        root = str(getattr(settings, 'ROOT_URL', '') or '').split(':')[0].strip('.').lower()

        if not root or host == root:
            return None

        suffix = '.' + root
        if not host.endswith(suffix):
            return False

        subdomain = host[:-len(suffix)]
        if not subdomain or '.' in subdomain:
            # deeper nesting (a.b.example.com) is not a place
            return False
        if subdomain in get_reserved_subdomains():
            return None
        return subdomain

    @classmethod
    def get_protocol(cls, request):
        return 'https' if request.is_secure() else 'http'


class OldSlugRedirectMiddleware:
    """
    301 from an old slug to the one the location has now.

    Before slugs were qualified by place, a duplicate's slug ended in its OSM
    id -- ``station-road-25986049`` -- and those links are in search engines'
    indexes. Optional: add it to ``MIDDLEWARE`` before PlaceSubdomainMiddleware,
    so the 404 a place subdomain raises reaches it, and that middleware then
    also asks it about an old place slug before cutting the id off.

    And from a slug an earlier pack gave, which a later one qualified
    otherwise: ``boza-wola-bramki`` to ``boza-wola`` (search.former_slugs).

    Only a 404 is looked at, so a request that finds its page costs nothing.
    Of the path's segments shaped like slugs, the last eight -- the
    ``LOCATIONS_OLD_SLUG_SEGMENTS`` last: an old slug before more segments
    than that is not looked at -- that are no slugs of today's are resolved,
    under the place of the subdomain if there is one; the request is
    redirected when any of them resolved. Their searches, and the
    subdomain's, are given LOCATIONS_OLD_SLUG_TIMEOUT seconds together; a
    cluster that does not answer in them, or fails (an OpenSearchException),
    leaves the 404 as it was. See search.old_slugs.resolve_old_slug.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if response.status_code != 404:
            return response
        from opensearchpy.exceptions import OpenSearchException

        from .search.old_slugs import SLUG_SHAPED, Searches, resolve_old_slug, say_unanswered

        within = getattr(request, 'subdomain', None) or None
        segments = request.path.split('/')
        changed = False
        # the subdomain's, if it asked: their seconds are given to both, and
        # what failed there is not asked again
        searches = Searches.of(request)
        if searches.failed:
            return response
        shaped = [i for i, segment in enumerate(segments) if SLUG_SHAPED.match(segment)]
        asked = get_old_slug_segments()
        for i in shaped[-asked:] if asked else ():
            try:
                new = resolve_old_slug(segments[i], within=within, client=searches)
            except OpenSearchException as error:
                # once: a cluster that does not answer one search would not
                # answer the next either, and the 404 stays one
                say_unanswered(request.path, error)
                return response
            if new:
                segments[i], changed = new, True
        if not changed:
            return response
        # a path begun //evil.example/<old slug> is not sent to evil.example:
        # a Location of //host is another site to a browser, as Django's
        # CommonMiddleware knows
        url = escape_leading_slashes(iri_to_uri('/'.join(segments)))
        query = request.META.get('QUERY_STRING')
        return HttpResponsePermanentRedirect(url + ('?' + query if query else ''))
