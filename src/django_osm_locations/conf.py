"""
Settings this app reads, with sensible fallbacks.

Everything is optional: the app works unconfigured, but once it is installed
from PyPI its own package directory is inside site-packages and is the wrong
place to write multi-gigabyte OSM extracts or cache files. Point these at a
writable location in your project instead.
"""
import logging
import math
import os
import re

from django.conf import settings

logger = logging.getLogger(__name__)


def _project_dir():
    """
    Best-effort writable base directory.

    ``BASE_DIR`` is a convention from ``django-admin startproject``, not part of
    Django's own settings, so it may legitimately be missing.
    """
    base_dir = getattr(settings, 'BASE_DIR', None)
    return str(base_dir) if base_dir else os.getcwd()


def get_data_dir():
    """
    Where OSM ``.pbf`` extracts are downloaded to and read from.

    Set ``LOCATIONS_DATA_DIR`` in settings. Defaults to ``<BASE_DIR>/osm_data``.
    """
    return str(getattr(settings, 'LOCATIONS_DATA_DIR', None) or os.path.join(_project_dir(), 'osm_data'))


def get_cache_dir():
    """
    Where the importer's node/way/relation caches are written.

    Set ``LOCATIONS_CACHE_DIR`` in settings. Defaults to ``<BASE_DIR>``.
    """
    return str(getattr(settings, 'LOCATIONS_CACHE_DIR', None) or _project_dir())


#: Where OldSlugRedirectMiddleware is to be found in ``MIDDLEWARE``.
OLD_SLUG_MIDDLEWARE = 'django_osm_locations.middleware.OldSlugRedirectMiddleware'


def old_slug_redirects():
    """Whether old slugs are redirected: OldSlugRedirectMiddleware is installed."""
    return OLD_SLUG_MIDDLEWARE in (getattr(settings, 'MIDDLEWARE', None) or ())


def get_old_slug_cache_timeout():
    """
    How long, in seconds, an old slug's answer is kept, found or not.

    Set ``LOCATIONS_OLD_SLUG_CACHE_TIMEOUT``. A day by default: crawlers ask
    the same old links again and again, and the data changes with a release.
    """
    return int(getattr(settings, 'LOCATIONS_OLD_SLUG_CACHE_TIMEOUT', 24 * 3600))


def get_old_slug_segments():
    """
    How many of a 404's path's last segments shaped like slugs are asked
    about, as old slugs.

    Set ``LOCATIONS_OLD_SLUG_SEGMENTS``. Eight by default: a location's slug
    is near its URL's end -- ``/ulica/<slug>/zdjecia/strona/2/`` -- and each
    costs up to four searches; every segment was, and one request for
    /a1/a2/.../a1000/ made two thousand.
    """
    asked = getattr(settings, 'LOCATIONS_OLD_SLUG_SEGMENTS', None)
    try:
        return max(0, int(8 if asked is None else asked))
    except (TypeError, ValueError, OverflowError):
        return _misread('LOCATIONS_OLD_SLUG_SEGMENTS', asked, 8)


#: The fewest seconds old slugs are given: a search's try takes half a
#: second at least (search.old_slugs.SHORTEST_TRY), so half a second, less
#: what building the client takes, was none -- and one try of half, the
#: other of the rest, is what one second gives.
OLD_SLUG_SECONDS_LEAST = 1.0

#: LOCATIONS_SEARCH_TIMEOUT's form, "2s", and "500ms": seconds, as a number
#: is.
_SECONDS = re.compile(r'\s*(?P<number>[0-9]+(?:\.[0-9]*)?)\s*(?P<unit>ms|s)?\s*')


def get_old_slug_timeout():
    """
    Seconds the searches of one 404 for old slugs are given, all of them --
    both middlewares' -- together.

    Set ``LOCATIONS_OLD_SLUG_TIMEOUT``: a number, or ``"5s"`` and
    ``"1500ms"`` as LOCATIONS_SEARCH_TIMEOUT is set; a second at least.
    Five by default (and for ``None``): a cluster that answers takes
    milliseconds, and one that does not held a worker for minutes, then made
    the 404 a 500.
    """
    asked = getattr(settings, 'LOCATIONS_OLD_SLUG_TIMEOUT', None)
    if asked is None:
        seconds = 5.0
    else:
        shape = _SECONDS.fullmatch(asked) if isinstance(asked, str) else None
        try:
            if isinstance(asked, (int, float)) and not isinstance(asked, bool):
                seconds = float(asked)
            elif shape is not None:
                seconds = float(shape['number']) / (1000 if shape['unit'] == 'ms' else 1)
            else:
                seconds = None
        except OverflowError:
            seconds = None
        # nor of no end: a socket's timeout of inf raises, as a refused one
        if seconds is None or not math.isfinite(seconds):
            return _misread('LOCATIONS_OLD_SLUG_TIMEOUT', asked, 5.0)
    return max(OLD_SLUG_SECONDS_LEAST, seconds)


_misread_said = set()


def _misread(setting, asked, default):
    """The default for a setting that cannot be read, said once a process: not a 500 at every 404."""
    if (setting, repr(asked)) not in _misread_said:
        _misread_said.add((setting, repr(asked)))
        logger.warning('%s = %r cannot be read; %r is used', setting, asked, default)
    return default


def get_reserved_subdomains():
    """
    Subdomains that are never treated as a place slug.

    Set ``LOCATIONS_RESERVED_SUBDOMAINS`` in settings to override. Without this,
    ``www.example.com`` is looked up as a place called "www" and 404s.
    """
    reserved = getattr(settings, 'LOCATIONS_RESERVED_SUBDOMAINS', None)
    if reserved is None:
        reserved = {'www', 'api', 'admin', 'static', 'media', 'mail'}
    return {str(name).lower() for name in reserved}


def ancestor_names_cache_timeout():
    """
    Seconds a translated ancestor name is remembered by the API.

    Set ``LOCATIONS_ANCESTOR_NAMES_CACHE_TIMEOUT``. An hour by default: the
    names change only when a newer pack is loaded. 0 asks the index each time.
    """
    return int(getattr(settings, 'LOCATIONS_ANCESTOR_NAMES_CACHE_TIMEOUT', 3600))
