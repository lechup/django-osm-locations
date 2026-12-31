"""
Building indexes from PostGIS.

The rebuild is deliberately non-destructive on both sides: it never touches the
database, and it never deletes the index that is currently serving traffic. A
rebuild writes a brand new index, compares its document count against the
database, and only then moves the alias across.
"""
import itertools
import queue
import threading
from datetime import datetime, timezone

from django.conf import settings
from django.db import connection, transaction
from django.db.models.expressions import RawSQL

from ..registries import registry_editions
from ..utils.progress import progress
from .client import get_client, get_index_prefix
from .indexes import INDEXES


def _load_bulk():
    try:
        from opensearchpy.helpers import bulk
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise ImportError(
            "Searching needs opensearch-py. "
            "Install it with: pip install 'django-osm-locations[search]'"
        ) from exc
    return bulk


def _bulk_item(error):
    """A bulk error's item: ``{'index': {...}}`` unwrapped."""
    return next(iter(error.values()))


def _geometry_refused(error):
    """Whether a bulk error is OpenSearch refusing the document's geometry."""
    item = _bulk_item(error)
    detail = item.get('error') or {}
    return (isinstance(detail, dict) and detail.get('type') == 'mapper_parsing_exception'
            and '[geometry]' in detail.get('reason', ''))


def new_index_suffix():
    return datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')


#: Threads sending bulk requests beside the one building the documents.
BULK_THREADS = 2

#: What a build says of itself, in its index's mapping ``_meta``: that it
#: began -- ``{'complete': False}``, written as the index is made -- and,
#: once every document is in and counted, that it was done. An index of
#: none was built before builds said so. One that never said it was done --
#: crashed, killed, short, or building still -- is no rollback, nor what
#: ``locations_index_cleanup --forward`` promotes, nor promoted by the
#: reindex. It is left as it is: deleted, a bulk still on its way would
#: make it again, with a mapping of its own and nothing said.
BUILT = 'built'


#: Seconds to say it, after days of building: a cluster busy merging is slow to answer.
MARK_TIMEOUT = 120


def mark_built(index, documents, client):
    """Say in its ``_meta`` that ``index`` was built whole, of ``documents`` counted."""
    found = client.indices.get_mapping(index=index, params={'request_timeout': MARK_TIMEOUT})
    meta = dict((next(iter(found.values())).get('mappings') or {}).get('_meta') or {})
    # the whole _meta is written again: put_mapping replaces it
    meta[BUILT] = {'complete': True, 'documents': documents}
    client.indices.put_mapping(index=index, body={'_meta': meta}, params={'request_timeout': MARK_TIMEOUT})


def unfinished(names, client):
    """Of the indexes ``names``, those whose build said it began and never that it was done."""
    names, found = list(names), {}
    # some at a time: the names go in the request line, which OpenSearch
    # takes up to 4 kB of; and one deleted since it was listed is passed over
    for start in range(0, len(names), 40):
        found.update(client.indices.get_mapping(index=','.join(names[start:start + 40]),
                                                params={'ignore_unavailable': 'true',
                                                        'request_timeout': MARK_TIMEOUT}))
    return {name for name, mapping in found.items() if _built(mapping).get('complete') is False}


def _built(mapping):
    """What an index's mapping says of its build: ``{}`` where it says nothing, or nothing readable."""
    meta = (mapping.get('mappings') or {}).get('_meta')
    built = meta.get(BUILT) if isinstance(meta, dict) else None
    return built if isinstance(built, dict) else {}


#: The refresh while a new index is written, and after: none, then the default.
#: Nothing searches an index before it is promoted, and every refresh makes a
#: new segment for the merges to fold in again.
WRITING, WRITTEN = '-1', None


class Reindexer:
    """
    Rebuild one location type's index.

    Usage is three steps so a caller can inspect between them:

        reindexer.create()     # new empty index
        reindexer.populate()   # stream rows from PostGIS
        reindexer.promote()    # point the alias at it
    """

    def __init__(self, index, client=None, prefix=None, suffix=None, batch_size=500,
                 show_progress=None, country=None, token=None, former_slugs=None,
                 bulk_threads=BULK_THREADS):
        self.index = index
        self.client = client or get_client()
        self.prefix = prefix or get_index_prefix()
        self.suffix = suffix or new_index_suffix()
        #: A Country row when this rebuild covers one country, None for all of
        #: them. Decides which rows are indexed, what the index is called, and
        #: -- the part that matters most -- which other indexes the alias is
        #: taken away from.
        self.country = country
        #: What names this rebuild's indexes and decides what it replaces, when
        #: not the country's code: one state of the United States, ``us-ca``,
        #: replaces that state and leaves the other 52 under the alias.
        self.token = token
        self.batch_size = batch_size
        #: The slugs of the packs before, a search.former_slugs.FormerSlugs
        #: already loaded, or None for a build that has none.
        self.former_slugs = former_slugs
        #: Threads sending the bulk requests while this one builds the next
        #: documents; 0 sends from this thread, between batches.
        self.bulk_threads = bulk_threads
        self.indexed = 0
        #: ``(id, name, reason)`` of the documents indexed without the
        #: geometry OpenSearch refused.
        self.without_geometry = []
        # None leaves it to terminal detection, matching the importer
        if show_progress is None:
            show_progress = getattr(settings, 'LOCATIONS_SHOW_PROGRESS', None)
        self.show_progress = show_progress

    @property
    def alias(self):
        return self.index.alias(self.prefix)

    @property
    def index_name(self):
        return self.index.index_name(self.prefix, self.suffix, self.country_token)

    @property
    def country_token(self):
        """
        The country's ISO 3166-1 alpha-2, lowercased, or None -- or the token
        it was given, ``us-ca``, for a country built a part at a time.
        """
        if getattr(self, 'token', None):
            return self.token
        return self.country.iso2.lower() if self.country else None

    @property
    def country_iso2(self):
        """The country's ISO 3166-1 alpha-2, which says how its names read in Latin letters."""
        return self.country.iso2 if self.country else None

    def queryset(self):
        """
        Rows to index, narrowed to one country when this is a country build.

        Country itself carries no denormalised country array -- it is what the
        arrays point at -- so it is matched on its own primary key.
        """
        queryset = self.index.queryset()
        if not self.country:
            return queryset
        if 'country' in (getattr(self.index.model, 'denorm_fields', None) or ()):
            # The expression migration 0042 indexes, written out the same way
            # so the planner recognises it. country__contains asked the same
            # question of an unindexed array: every country's addresses were
            # found by reading the whole 12GB table, and a country imported
            # last waited for the scan to reach its rows before the first
            # document went out.
            column = '"{}"."country"'.format(self.index.model._meta.db_table)
            # and unordered: a document's id is its row's, so the order is
            # nobody's concern, and sorting Germany's 20 million addresses
            # spilled 12GB to disk before the first one went out
            return queryset.annotate(_country_slug=RawSQL(
                "coalesce(nullif({0}[1][2], ''), {0}[2][2])".format(column), (),
            )).filter(_country_slug=self.country.slug).order_by()
        return queryset.filter(pk=self.country.pk)

    def database_count(self):
        return self.queryset().count()

    def indexed_count(self, name=None):
        """Documents in an index, or 0 when it does not exist."""
        name = name or self.index_name
        if not self.client.indices.exists(index=name):
            return 0
        self.client.indices.refresh(index=name)
        return int(self.client.count(index=name)['count'])

    def live_count(self):
        """Documents currently served through the alias."""
        if not self.client.indices.exists_alias(name=self.alias):
            return 0
        self.client.indices.refresh(index=self.alias)
        return int(self.client.count(index=self.alias)['count'])

    def create(self):
        body = self.index.body()
        # the dates of the registers' data its rows were added from, to go
        # with it into its snapshot, for the pack's NOTICE
        editions = registry_editions()
        meta = body['mappings'].setdefault('_meta', {})
        if editions:
            meta['registries'] = editions
        # begun, not done: mark_built says so once it is counted
        meta[BUILT] = {'complete': False}
        self.client.indices.create(index=self.index_name, body=body)
        return self.index_name

    def mark_built(self, documents):
        """Say on the index this run built that it is whole: of ``documents``, counted."""
        mark_built(self.index_name, documents, self.client)

    def _batches(self, total=None):
        """
        Documents to index, a list of bulk actions at a time, with a progress bar.

        Indexing a country is hundreds of thousands of documents and several
        minutes; the bar goes to stderr so piping stdout still works.
        """
        rows = iter(progress(
            self.queryset().iterator(chunk_size=self.batch_size),
            total=total,
            desc=self.index.name,
            unit='doc',
            show=self.show_progress,
        ))
        # a batch at a time, so the OSM ids of what was merged into each row
        # are one query per batch rather than one per row
        populations = {}
        for batch in iter(lambda: list(itertools.islice(rows, self.batch_size)), []):
            merged = self.index.merged_osm_ids([obj.id for obj in batch])
            twins = self.index.twin_fields([obj.id for obj in batch])
            populations = self.index.place_populations(batch, populations)
            former = self._former(batch, merged)
            yield [{
                '_index': self.index_name,
                '_id': obj.id,
                '_source': self.index.document(obj, merged.get(obj.id), twins.get(obj.id),
                                               populations, self.country_iso2,
                                               former.get(obj.id)),
            } for obj in batch]

    def _send(self, bulk, batches):
        """
        ``(indexed, errors)``: ``batches`` sent with the bulk helper.

        The documents are built here and sent by ``bulk_threads`` threads of
        their own, so each waits on the other no longer: building one batch
        is queries and Python, indexing one is OpenSearch's analysis, and one
        after the other each half of the reindex sat idle while the other
        worked. Only the sending moves: a batch is read on this thread's
        connection, which holds the transaction the cursor needs and the
        former slugs' temporary table. A few batches wait at most, so
        memory stays a few batches whatever the country.

        A sender that fails stops the building and its error is raised here;
        the other senders finish what they hold.
        """
        if not self.bulk_threads:
            actions = (action for batch in batches for action in batch)
            return bulk(self.client, actions, chunk_size=self.batch_size, raise_on_error=False)
        waiting = queue.Queue(maxsize=2 * self.bulk_threads)
        results, failures = [], []

        def taken():
            while True:
                batch = waiting.get()
                if batch is None:
                    return
                yield from batch

        def sender():
            actions = taken()
            try:
                results.append(bulk(self.client, actions, chunk_size=self.batch_size,
                                    raise_on_error=False))
            except BaseException as exc:  # raised again on the building thread
                failures.append(exc)
                for _ in actions:  # what still comes, until its end, so the builder never waits
                    pass

        threads = [threading.Thread(target=sender, name='bulk-{}'.format(n), daemon=True)
                   for n in range(self.bulk_threads)]
        for thread in threads:
            thread.start()
        try:
            for batch in batches:
                if failures:
                    break
                waiting.put(batch)
        finally:
            # a building cut short closes its cursor now, in the transaction
            # it was opened in, not whenever it is collected
            getattr(batches, 'close', lambda: None)()
            for _ in threads:
                waiting.put(None)
            for thread in threads:
                thread.join()
        if failures:
            raise failures[0]
        return (sum(indexed for indexed, _ in results),
                [error for _, errors in results for error in errors])

    def _refresh(self, interval):
        self.client.indices.put_settings(
            index=self.index_name, body={'index': {'refresh_interval': interval}})

    def _former(self, batch, merged):
        """``{id: [slug, ...]}``: what the packs before called the rows of ``batch``."""
        if self.former_slugs is None:
            return {}
        documents = []
        for obj in batch:
            osm = dict({
                'node_id': getattr(obj, 'node_osm_id', None),
                'way_id': getattr(obj, 'way_osm_id', None),
                'relation_id': getattr(obj, 'relation_osm_id', None),
            }, **(merged.get(obj.id) or {}))
            documents.append((obj.id, osm, getattr(obj, 'house_number', None), obj.slug,
                              getattr(obj, 'registry_id', None) or None))
        return self.former_slugs.for_batch(self.index.name, documents)

    def populate(self, total=None):
        """
        Stream the queryset into the index.

        Inside a transaction, because outside one Django declares the
        server-side cursor WITH HOLD, and Postgres answers that by writing the
        whole result to a temporary file before handing over the first row: 25
        minutes of silence before Poland's 6.9 million addresses, 20 before
        Denmark's 2.6 million. Without the hold, rows arrive as they are read.

        A cursor is planned for its first tenth of rows, and for a fast start
        the planner walks the primary key and tests every row's country:
        Germany's streets came out of all 11 million at 25 a second, where
        the country index and a sort fetch them all in minutes. Every row is
        read, so the cursor is planned for all of them.

        A geometry OpenSearch refuses costs that document its geometry, not
        the run. Mecklenburg-Vorpommern's coastal waters, clipped to land,
        were 9,651 crumbs along the coast, one of them a triangle too thin for
        OpenSearch to tell which way round it goes: "Cannot determine
        orientation". It failed the bulk request it was in, and with it
        Germany's reindex, three days into the country's build. Such a
        document goes in again without its geometry and is listed in
        ``without_geometry``; any other refusal still fails the run.

        The index is not refreshed while it is written: nothing searches it
        before it is promoted. Its refresh is the default again once the
        writing ends, however it ends.
        """
        bulk = _load_bulk()
        self._refresh(WRITING)
        try:
            with transaction.atomic():
                if connection.vendor == 'postgresql':
                    with connection.cursor() as cursor:
                        cursor.execute('SET LOCAL cursor_tuple_fraction = 1.0')
                success, errors = self._send(bulk, self._batches(total=total))
        finally:
            self._refresh(WRITTEN)
        refused = [error for error in errors if _geometry_refused(error)]
        others = [error for error in errors if not _geometry_refused(error)]
        if others:
            from opensearchpy.helpers import BulkIndexError

            raise BulkIndexError(
                '{} document(s) failed to index.'.format(len(others)), others)
        success += self._index_without_geometry(refused)
        self.indexed = success
        self.client.indices.refresh(index=self.index_name)
        return success, errors

    def _index_without_geometry(self, refused):
        """Index again, with no geometry, the documents whose geometry was refused."""
        if not refused:
            return 0
        reasons = {}
        for error in refused:
            item = _bulk_item(error)
            cause = item['error'].get('caused_by') or item['error']
            reasons[int(item['_id'])] = cause.get('reason', '')
        indexed = []
        merged = self.index.merged_osm_ids(list(reasons))
        twins = self.index.twin_fields(list(reasons))
        refused_rows = list(self.queryset().filter(pk__in=list(reasons)))
        populations = self.index.place_populations(refused_rows)
        for obj in refused_rows:
            document = self.index.document(obj, merged.get(obj.id), twins.get(obj.id), populations,
                                           self.country_iso2)
            document['geometry'] = None
            self.client.index(index=self.index_name, id=obj.id, body=document)
            indexed.append((obj.id, obj.name, reasons[obj.id]))
        self.without_geometry.extend(sorted(indexed))
        return len(indexed)

    def replaces(self, index_name):
        """
        Whether this rebuild supersedes an index already under the alias.

        A country rebuild replaces only that country. Rebuilding Poland must
        leave Denmark under the alias, or merging countries would mean each
        import silently evicting the last -- the alias is the whole mechanism
        by which several countries are searched as one.

        A rebuild covering everything replaces everything, country indexes
        included.
        """
        if index_name == self.index_name:
            return False
        stem = '{}-{}-'.format(self.prefix, self.index.name)
        if not index_name.startswith(stem):
            return False
        if not self.country:
            return True
        return index_name[len(stem):].startswith('{}-'.format(self.country_token))

    def country_indexes_under_alias(self):
        """
        The country indexes under the alias -- a pack loaded, or a country
        built with ``--country`` -- that this rebuild would take out of search.

        None for a country rebuild, which replaces only its own. A rebuild of
        everything replaces them all, and does not bring them back unless the
        database holds those countries: a database that serves packs holds
        none of them, so rebuilding it from that database empties the search
        of every country loaded.
        """
        if self.country or getattr(self, 'token', None):
            return []
        stem = '{}-{}-'.format(self.prefix, self.index.name)
        found = []
        for name in self.aliased_indexes():
            if not name.startswith(stem):
                continue
            token, _, stamp = name[len(stem):].rpartition('-')
            if token and stamp.isdigit():
                found.append(name)
        return found

    def indexes_of_everything_under_alias(self):
        """For a rebuild of everything, the token-less indexes under the alias, <stem><digits>."""
        if self.country is not None:
            return []
        stem = '{}-'.format(self.alias)
        return sorted(name for name in self.aliased_indexes()
                      if name.startswith(stem) and name[len(stem):].isdigit())

    def by_name(self):
        """
        What a rebuild of everything would evict, told by the names under the
        alias alone: the country indexes, and more than one index of
        everything, one of them a pack.
        """
        found = ['{}: a country index, which a rebuild of everything does not bring back'.format(name)
                 for name in self.country_indexes_under_alias()]
        everything = self.indexes_of_everything_under_alias()
        if len(everything) > 1:
            # one database builds one; more is a pack beside it, and the sum
            # of both would hide a pack smaller than the database's own
            found.append('{}: indexes of everything, more than one database builds -- one a pack, '
                         'which a rebuild of everything replaces too'.format(', '.join(everything)))
        return found

    def evictions(self, documents):
        """
        Why promoting this build, with ``documents`` in it, would take what is
        served out of search; empty where it would not.

        By name, a rebuild of everything and the country indexes under the
        alias (see country_indexes_under_alias). By what is in them, any
        rebuild and the indexes it replaces: a build may drop rows -- merged
        duplicates, what was deleted upstream -- but not half of them. Fewer
        than that is a database that does not hold what is served: a pack,
        with or without a country in its name, or a country whose row the
        migrations seed in every database, rebuilt from none of its data.
        """
        found = self.by_name()
        counted = {}
        for name in self.aliased_indexes():
            if self.replaces(name):
                try:
                    counted[name] = self.indexed_count(name)
                except Exception as error:
                    # not a count of nothing: red while it recovers after a
                    # restart, closed to be opened again, a timeout -- each
                    # still holds what it serves. Said with the rest, so that
                    # nothing else found goes unsaid
                    found.append(Uncounted('{}: could not be counted ({}: {}) -- red while it '
                                           'recovers, closed, or the cluster busy: wait for it and '
                                           'run again'.format(name, type(error).__name__, error)))
        served = sum(counted.values())
        # a few documents fewer of a small type -- three subareas become one
        # -- is a rebuild; a pack's is thousands. None at all is not, however
        # small: the Vatican's pack has under a hundred addresses
        if counted and documents * 2 < served and (served - documents > EVICTION_LEAST or not documents):
            found.append('{}: {} documents served, {} from this database'.format(
                ', '.join(sorted(counted)), served, documents))
        return found

    def delete(self):
        """Delete the index this run built: one refused, never one served."""
        if self.client.indices.exists(index=self.index_name) and self.index_name not in self.aliased_indexes():
            self.client.indices.delete(index=self.index_name)

    def promote(self):
        """
        Move the alias onto the new index, atomically.

        The previously aliased index is left in place: it is the rollback path,
        and removing it is a separate, explicit decision.
        """
        actions = [{'add': {'index': self.index_name, 'alias': self.alias}}]
        replaced = [old for old in self.aliased_indexes() if self.replaces(old)]
        for old in replaced:
            actions.append({'remove': {'index': old, 'alias': self.alias}})
        self.client.indices.update_aliases(body={'actions': actions})
        return replaced

    def aliased_indexes(self):
        """Indexes the alias currently points at."""
        if not self.client.indices.exists_alias(name=self.alias):
            return []
        return sorted(self.client.indices.get_alias(name=self.alias))

    def existing_indexes(self):
        """Every index this type has ever built, oldest first."""
        pattern = self.index.index_name(self.prefix, '*')
        if not self.client.indices.exists(index=pattern):
            return []
        return sorted(self.client.indices.get(index=pattern))


class Uncounted(str):
    """A reason a rebuild stops that is no eviction found, but one that could not be looked for."""


def only_uncounted(found):
    """Whether every reason in ``{type: [why]}`` is an index that could not be counted."""
    reasons = [why for whys in found.values() for why in whys]
    return bool(reasons) and all(isinstance(why, Uncounted) for why in reasons)


#: Documents a build may lack of what it replaces, however small a share, before
#: the content rule counts it as a database that does not hold what is served.
EVICTION_LEAST = 100


def evictions(targets, built=False, rows=None):
    """
    ``{type: [why, ...]}`` of what promoting the rebuilds ``targets`` would
    take out of search (see Reindexer.evictions): with the rows the database
    holds, before a build -- ``rows``, ``{type: count}``, where counted
    already -- or with what was ``built``.
    """
    found = {}
    for reindexer in targets:
        if built:
            documents = reindexer.indexed_count()
        elif rows is not None and reindexer.index.name in rows:
            documents = rows[reindexer.index.name]
        else:
            documents = reindexer.database_count()
        why = reindexer.evictions(documents)
        if why:
            found[reindexer.index.name] = why
    return found


def evictions_message(found, how, pending=(), promoted=(), kept=()):
    """
    Why a rebuild stops before the aliases are touched, and what to do: ``how``
    to replace them anyway; ``pending``, the indexes built, refused and
    deleted; ``kept``, those built and kept, where nothing was found wrong but
    something could not be counted; ``promoted``, those of the run already
    under their aliases.
    """
    lines = ['This rebuild would take what is served out of search, which this database '
             'does not hold -- packs loaded, countries built with --country, or a country '
             'rebuilt from none of its data:']
    for name in sorted(found):
        lines.extend('  {}: {}'.format(name, why) for why in found[name])
    if promoted:
        lines.append('Promoted before that: {}.'.format(', '.join(promoted)))
    if pending:
        # what was refused is deleted: left, it is the newest of its country,
        # which locations_index_cleanup --forward promotes unchecked
        lines.append('Built, refused and deleted: {}.'.format(', '.join(pending)))
    if kept:
        lines.append('Built and kept, under no alias: {}; locations_index_cleanup --forward would '
                     'promote it without this check.'.format(', '.join(kept)))
    if only_uncounted(found):
        # replacing anyway is what the count was to make safe
        return '\n'.join(lines)
    lines.append('Rebuild a country this database holds with --country <importer name> -- unless '
                 'an index of everything answers for it too, beside which it would answer twice -- '
                 'or {} to replace them anyway.'.format(how))
    return '\n'.join(lines)


def reindexers(names=None, **kwargs):
    """Reindexers for the named location types, or all of them."""
    selected = names or list(INDEXES)
    unknown = [name for name in selected if name not in INDEXES]
    if unknown:
        raise ValueError(
            'Unknown location type(s): {}. Known: {}'.format(
                ', '.join(unknown), ', '.join(sorted(INDEXES))
            )
        )
    return [Reindexer(INDEXES[name], **kwargs) for name in selected]
