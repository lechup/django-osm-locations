"""
The slug a location has now, for the one it had before slugs were qualified
by place.

Every duplicate but the biggest used to get its OSM id appended --
``slug || '-' || COALESCE(relation_osm_id, way_osm_id, node_osm_id, id)``,
``station-road-25986049`` -- and links to those are out there, in search
engines among other places. The id is still on the location, or on the one
it was merged into (``osm.merged_*_ids``), so the old slug is followed by
it. The name before the id says which, where several objects share the
number: OSM numbers nodes, ways and relations separately. It is compared
loosely, since the names were transliterated differently then -- German
umlauts as "ue".

And for a slug an earlier pack gave, which a later one qualified otherwise
-- ``boza-wola-bramki`` is ``boza-wola`` now: every location carries those in
``former_slugs`` (see search.former_slugs), and one that does is followed
first, whatever its shape.

Read from the indexes, like the API, so it works with nothing but packs.
"""
import hashlib
import logging
import re
import threading
from difflib import SequenceMatcher
from time import monotonic

from django.core.cache import cache

from ..conf import get_old_slug_cache_timeout, get_old_slug_timeout
from ..utils.slugify import slugify
from .client import get_client, get_hosts, get_index_prefix
from .indexes import INDEXES

logger = logging.getLogger(__name__)

#: ``<slug>-<number>``: the shape of an old slug. Today's slugs can have it
#: too -- aleja-3-maja, a house number -- so a slug that exists is never
#: taken for an old one.
OLD_SLUG = re.compile(r'^(?P<name>.+)-(?P<number>\d+)$')

#: What a path segment has to look like to be asked about at all: what
#: Django's slugify leaves of anyascii's transliteration, and a qualifier's
#: hyphen.
SLUG_SHAPED = re.compile(r'^[a-z0-9_-]+$')

#: Where the number can be, in the order the old COALESCE took them, and the
#: location's own ids before those of what was merged into it.
ID_FIELDS = ('relation_id', 'way_id', 'node_id',
             'merged_relation_ids', 'merged_way_ids', 'merged_node_ids')

#: How alike the name before the number and the location's name must be.
#: Loose with the id to go by; close without, when the name is all there is.
SAME_NAME = 0.75
SAME_NAME_ALONE = 0.9

LONG_MAX = 2 ** 63 - 1

#: The longest slug there is: slugs are cut to it. A longer segment is none
#: -- and int() of more than 4,300 digits raises (Python 3.11 and later),
#: which made a 404 a 500.
LONGEST = 255

#: How long, at most, an answer of nothing is kept: a scanner's junk would
#: otherwise fill a small cache for a day, and push out what is worth keeping.
MISS_TIMEOUT = 300

#: Seconds between two lines in the log of a cluster that does not answer:
#: every 404 of an outage would say it, a scanner's thousand a second.
SAY_EVERY = 60

#: Seconds no 404 of this process searches after the cluster could not be
#: reached: each would wait its seconds out, and a few 404s a second would
#: hold every worker of a site whose cluster drops packets. An answer in the
#: cache is still given. A request's own seconds spent, or an error the
#: cluster answers with, pause nothing.
PAUSE = 30

#: The fewest seconds a try of a search is given: less, and a search near the
#: end of a request's seconds would time out on a cluster that is well.
SHORTEST_TRY = 0.5

#: The fewest seconds left that a try is begun with, the last given them
#: all: a try of SHORTEST_TRY that timed out leaves a little less than it,
#: and the next node would not be asked.
LEAST_LEFT = SHORTEST_TRY * 0.8

#: Searches unanswered late in their requests' seconds, in PAUSE seconds,
#: that pause the process as one unanswered with all of them does -- when
#: they are of half the requests that searched in them at least: a cluster
#: slow to answer -- a second each -- answers a 404's first searches, and
#: leaves its later ones unanswered, at every 404, holding a worker for all
#: its seconds. One well answers in milliseconds, and leaves a few at most,
#: a stall of it, among the hundreds answered.
LATE_TO_PAUSE = 3


class _Clock:
    """
    When this process last said so, till when it does not search, when
    searches were unanswered late in their requests' seconds, and till when
    one request asks the cluster again after a pause, which no other does:
    a threaded server's 404s would each wait their seconds out, and hold
    every thread, after every pause, before the first of them paused again.
    paused_till stays past until an answer: the pause is over, not the doubt.
    """
    said = float('-inf')
    paused_till = float('-inf')
    #: of the PAUSE seconds from when: the requests that searched, and the
    #: searches unanswered late in their seconds
    counted = (float('-inf'), 0, 0)
    asking_till = float('-inf')
    #: what one thread reads of them and sets, no other between
    lock = threading.Lock()


class _Shared:
    """
    The process's client for old slugs, and what it was built of: one, so
    that a node marked dead stays so for the next 404 -- its pool brings it
    back after a while -- and a connection is kept, not made again for each.
    """
    client = None
    of = None


def _client():
    """The process's quick_client, built again if its settings changed."""
    from django.conf import settings

    of = repr((get_old_slug_timeout(), getattr(settings, 'LOCATIONS_OPENSEARCH_HOSTS', None),
               getattr(settings, 'LOCATIONS_OPENSEARCH_CLIENT_KWARGS', None)))
    if _Shared.client is None or _Shared.of != of:
        _Shared.client, _Shared.of = quick_client(), of
    return _Shared.client


def quick_client():
    """
    A client for the searches of a 404, which tries once: Searches tries
    again, on the next node, each try given what is left of its seconds.
    """
    # no sniffing: the first sniff is made as the client is built, given the
    # client's timeout, of every node twice. And a node that did not answer
    # in time is marked dead, as one that refused is -- the transport marks
    # only what it would try again -- so that the next search goes to
    # another, not to it again, of half what is left each time: for PAUSE
    # seconds each time, not doubled up to half an hour, since a node well
    # but slow is marked so by a short try late in a request's seconds
    return get_client(timeout=get_old_slug_timeout(), retry_on_timeout=True, max_retries=0,
                      sniff_on_start=False, sniff_on_connection_fail=False, sniffer_timeout=None,
                      dead_timeout=PAUSE, timeout_cutoff=0)


def _tries():
    """
    How many tries a search is given: one a node, the hosts of the client's
    settings, and two of one -- a 503 of a load balancer is not the end.
    Each takes half of what is left of the request's seconds, the last all
    of it, and SHORTEST_TRY at least: a slow cluster of ten nodes is given
    as long as one of a node, and a node down leaves the next the rest.
    """
    from django.conf import settings

    hosts = (getattr(settings, 'LOCATIONS_OPENSEARCH_CLIENT_KWARGS', None) or {}).get('hosts') or get_hosts()
    return max(2, len(hosts) if isinstance(hosts, (list, tuple)) else 1)


def _spent():
    """The error of a request whose seconds are spent: a timeout, as a search's."""
    from opensearchpy.exceptions import ConnectionTimeout

    # what a ConnectionTimeout says is its info's
    return ConnectionTimeout('TIMEOUT', 'spent', Exception("the request's seconds for old slugs are spent"))


class Searches:
    """
    The searches of one request for old slugs -- PlaceSubdomainMiddleware's
    and OldSlugRedirectMiddleware's: a client for resolve_old_slug.

    They are given LOCATIONS_OLD_SLUG_TIMEOUT seconds together, from the
    first search: an answer in the cache, and what the request does before,
    take none. A search is tried up to _tries times, on the next node each
    time (the client's round, a node that failed marked dead), when a node
    does not answer or answers 502-504 -- each try half of what is left,
    the last all of it, SHORTEST_TRY at least -- so one node down, or slow,
    is no 404. A try's seconds bound its connecting and each read of the
    answer, not the try (urllib3's timeout): a node slow at both takes twice
    them, and one sending its answer a little at a time is bound by
    nothing -- the request's seconds are what the tries are given, not what
    they take, past a node that misbehaves so. The client is
    built at the first, so an answer in the cache needs no cluster; and
    after one fails, or the time is spent, none is tried. A cluster that
    gave a search no answer in any try -- not reached, not answering in
    time, answering 502-504 -- with nearly all of a request's seconds is not
    asked by any request of this process for PAUSE seconds: one hung behind
    a load balancer would hold a worker for all of them at every 404. Seconds
    the request had spent before pause nothing, unless LATE_TO_PAUSE
    searches were so unanswered in PAUSE seconds, of half the requests that
    searched in them at least, nor does an answer of an
    error. After a pause one request asks again, and the others are not
    searched for until it is answered, or its seconds are spent: on a
    threaded server each would wait its seconds out otherwise. The client
    is the process's (_client): a node marked dead by one 404 is not asked
    by the next.
    """

    def __init__(self):
        self.deadline = None
        self.tries = _tries()
        self.client = None
        self.failed = False
        #: whether this request is the one asking again after a pause
        self.asking = False

    @classmethod
    def of(cls, request):
        """The request's, made at its first need."""
        searches = getattr(request, '_old_slug_searches', None)
        if searches is None:
            searches = request._old_slug_searches = cls()
        return searches

    def search(self, **kwargs):
        from opensearchpy.exceptions import ConnectionError

        if self.failed:
            raise ConnectionError('N/A', 'a search of this request failed already', None)
        with _Clock.lock:
            now = monotonic()
            if now < _Clock.paused_till:
                self.failed = True
                raise ConnectionError('N/A', 'the cluster was not reached less than {} s ago'.format(PAUSE), None)
            if _Clock.paused_till > float('-inf') and not self.asking:
                # after a pause: one request asks, the rest wait for its answer
                if now < _Clock.asking_till:
                    self.failed = True
                    raise ConnectionError('N/A', 'the cluster is being asked again, after a pause', None)
                self.asking, _Clock.asking_till = True, now + get_old_slug_timeout()
        try:
            return self._search(**kwargs)
        finally:
            if self.asking and self.failed:
                # it did not hear, or it is done: another request asks
                with _Clock.lock:
                    _Clock.asking_till, self.asking = float('-inf'), False

    def _heard(self):
        """The cluster answered: the pause it was asked again after is over."""
        if self.asking:
            with _Clock.lock:
                _Clock.paused_till = _Clock.asking_till = float('-inf')
                self.asking = False

    def _search(self, **kwargs):
        from opensearchpy.exceptions import ConnectionError, OpenSearchException, TransportError

        if self.deadline is None:
            self.deadline = monotonic() + get_old_slug_timeout()
            with _Clock.lock:
                _count(asked=1)
        if self.client is None:
            try:
                self.client = _client()
            except OpenSearchException:
                self.failed = True
                raise
        whole = get_old_slug_timeout() * 0.9
        error, unanswered = None, True
        for tried in range(self.tries):
            left = self.deadline - monotonic()
            if left < LEAST_LEFT:
                break
            if tried == 0 and left < whole:
                # its seconds were spent in part before: what is not answered
                # in the rest says nothing of the cluster
                unanswered = False
            # the last, or one after which no try of SHORTEST_TRY is left: all
            last = tried == self.tries - 1 or left < SHORTEST_TRY + LEAST_LEFT
            try:
                answer = self.client.search(
                    request_timeout=left if last else max(SHORTEST_TRY, left / 2), **kwargs)
            except ConnectionError as failed:
                error = failed
            except TransportError as failed:
                if failed.status_code not in (502, 503, 504):
                    self._heard()
                    self.failed = True
                    raise
                error = failed
            except OpenSearchException:
                self._heard()
                self.failed = True
                raise
            else:
                self._heard()
                return answer
        self.failed = True
        if error is None:
            # the request's own seconds, which pause nothing
            raise _spent()
        with _Clock.lock:
            if not unanswered:
                # late in the request's seconds: says nothing of the cluster,
                # unless others were so too, lately, of half the 404s
                _, asked, late = _count(late=1)
                unanswered = late >= LATE_TO_PAUSE and late * 2 >= asked
            if unanswered:
                _Clock.paused_till = monotonic() + PAUSE
                _Clock.counted = (float('-inf'), 0, 0)
        raise error


def _count(asked=0, late=0):
    """
    Count requests that searched, and searches unanswered late, in the PAUSE
    seconds begun with the first of them; their counts, under _Clock.lock.
    """
    now = monotonic()
    since, were_asked, were_late = _Clock.counted
    if now - since >= PAUSE:
        since, were_asked, were_late = now, 0, 0
    _Clock.counted = (since, were_asked + asked, were_late + late)
    return _Clock.counted


def say_unanswered(path, error):
    """In the log, once a minute at most, that old slugs were not looked up."""
    now = monotonic()
    if now - _Clock.said < SAY_EVERY:
        return
    _Clock.said = now
    # repr: a path's %0A is a newline by now, and would write a line of its own
    logger.warning('Old slugs not looked up, for %r and any other in the next %d s: %s',
                   path[:200], SAY_EVERY, error)

def resolve_old_slug(slug, types=None, within=None, client=None):
    """
    The slug ``slug`` is now, or None when it is current or cannot be told:
    a slug an earlier pack gave, or one ending in an OSM id.

    ``types`` limits the location types. ``within`` is an ancestor's slug --
    a place subdomain's: an old slug whose number is nowhere in the data any
    more, the object deleted from OSM, is looked for by its name under it,
    and followed when exactly one location fits.

    Searched with ``client``, or get_client's -- the middlewares give theirs,
    Searches -- only when the answer is not in the cache. The cluster's
    failure is raised (an OpenSearchException), and nothing of it is kept.
    """
    if not slug or len(slug) > LONGEST:
        return None
    key = _key(slug, types, within)
    cached = cache.get(key)
    if cached is not None:
        return cached or None
    found = _resolve(slug, types, within, client or get_client())
    timeout = get_old_slug_cache_timeout()
    cache.set(key, found or '', timeout if found else min(timeout, MISS_TIMEOUT))
    return found


def _key(slug, types, within):
    return 'django-osm-locations:old-slug:' + hashlib.md5('{}|{}|{}'.format(
        ','.join(sorted(types or [])), within or '', slug).encode('utf-8')).hexdigest()


def _resolve(slug, types, within, client):
    prefix = get_index_prefix()
    index = ','.join(INDEXES[name].alias(prefix) for name in (types or INDEXES))
    filters = [{'term': {'ancestry_slugs': within}}] if within else []

    def search(should, scoped=True):
        return client.search(index=index, ignore_unavailable=True, body={
            'size': 50, '_source': ['slug', 'name', 'osm'],
            'query': {'bool': {'should': should, 'minimum_should_match': 1,
                               'filter': filters if scoped else []}},
        })['hits']['hits']

    # a slug of today's anywhere is not an old one, whatever its shape: when
    # an earlier pack's slug is another location's now, that one keeps it
    if search([{'term': {'slug': slug}}], scoped=False):
        return None
    chosen = _former(search, slug, within)
    if chosen:
        return chosen
    match = OLD_SLUG.match(slug)
    if not match:
        return None
    name, digits = match.group('name'), match.group('number')
    number = int(digits) if len(digits) <= len(str(LONG_MAX)) else LONG_MAX + 1
    if number <= LONG_MAX:
        # wherever it is now: the id says which, and the street may have
        # changed place since
        hits = search([{'term': {'osm.{}'.format(field): number}} for field in ID_FIELDS],
                      scoped=False)
        chosen = _best(hits, name, number, SAME_NAME)
        if chosen:
            return chosen
    if within:
        hits = search([{'term': {'slug': name}}, {'prefix': {'slug': name + '-'}}])
        named = [h for h in hits if _alike(h['_source'].get('name'), name) >= SAME_NAME_ALONE]
        if len(named) == 1:
            return named[0]['_source']['slug']
    return None


def _former(search, slug, within):
    """
    The slug of the one location an earlier pack called ``slug``, or None.

    Two can have had it, a split or a merge apart: then the one under the
    subdomain's place, if only one is.
    """
    current = {hit['_source']['slug'] for hit in search([{'term': {'former_slugs': slug}}],
                                                         scoped=False)}
    if len(current) == 1:
        return current.pop()
    if len(current) > 1 and within:
        current = {hit['_source']['slug'] for hit in search([{'term': {'former_slugs': slug}}])}
        if len(current) == 1:
            return current.pop()
    return None


def _alike(location_name, old_name):
    return SequenceMatcher(None, slugify(location_name or ''), old_name).ratio()


def _holds(value, number):
    return number in value if isinstance(value, list) else value == number


def _best(hits, name, number, threshold):
    """The location the number and the name agree on, or None when two do equally."""
    ranked = []
    for hit in hits:
        osm = hit['_source'].get('osm') or {}
        where = next((i for i, field in enumerate(ID_FIELDS) if _holds(osm.get(field), number)),
                     None)
        alike = _alike(hit['_source'].get('name'), name)
        if where is not None and alike >= threshold:
            ranked.append((where, -alike, hit['_source']['slug']))
    ranked.sort()
    if not ranked or (len(ranked) > 1 and ranked[0][:2] == ranked[1][:2]
                      and ranked[0][2] != ranked[1][2]):
        return None
    return ranked[0][2]
