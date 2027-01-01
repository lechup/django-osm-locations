"""
A country's own register of addresses, beside OSM's.

OSM's addresses are where somebody mapped them, and Poland's register holds
the houses nobody has mapped yet: 493,238 of PRG's 8,624,700 points had no
OSM address in the extract of 2026-12-26, 65,000 of them with none within
100 m. A register adds those, and gives a postcode to an OSM address that has
none; it changes nothing else OSM has, and OSM's row stands for the house
wherever both have it.

Finland's, Ryhti, holds more than OSM does: 1.1 million of its 1.9 million
addresses of 2026-12-29 were not among OSM's 853,588. Switzerland's,
swisstopo's directory of building addresses, had 341,415 of its 2.47 million
OSM had not; Austria's, BEV's address register, about 276,685 of its 2.5
million; Belgium's, BeST-Address, 606,665 of its 4.6 million.

A country's importer names its registers (``BaseImporter.registries``). The
import downloads each with the extract, before anything is read, and adds its
addresses once OSM's are written; ``locations_add_registry_addresses`` adds
them again to a database already imported. LOCATIONS_REGISTRY_ADDRESSES =
False leaves every register out.
"""
import os
from datetime import date, datetime, timezone

from django.conf import settings

from ..conf import get_data_dir


def enabled():
    return bool(getattr(settings, 'LOCATIONS_REGISTRY_ADDRESSES', True))


def registry_token(registry_id):
    """
    What tells a register's house apart in a slug where nothing else does,
    as an OSM id tells OSM's: ``prg-d7329c9b`` of ``PRG:d7329c9b-5d6f-...``.
    The same in every database and pack, where a row's id is not. None for
    OSM's.
    """
    code, _, local = (registry_id or '').partition(':')
    return '{}-{}'.format(code.lower(), local[:8]) if code and local else None


def registry_token_sql(column):
    """registry_token, as SQL of ``column``."""
    # no LIKE: its % would be a placeholder where the SQL is run with parameters
    return ("CASE WHEN split_part({c}, ':', 1) <> '' AND split_part({c}, ':', 2) <> '' "
            "THEN lower(split_part({c}, ':', 1)) || '-' || left(split_part({c}, ':', 2), 8) END").format(c=column)


class RegistryError(Exception):
    """A register that cannot be read, or not as the one it is meant to be."""


class Registry:
    #: What an address it added carries in ``registry_id`` before its own id.
    code = ''
    #: Who publishes it, as an attribution names it.
    attribution = ''
    url = ''
    #: Where it is kept, in the data directory.
    file_name = ''
    #: What a pack's NOTICE says of it (notice()): its name, the credit its
    #: licence asks for word for word, the licence and where it is read.
    title = ''
    credit = ''
    licence = ''
    licence_url = ''
    #: What was done with its data, as its licence asks to be told.
    changes = ('Only the houses OpenStreetMap does not have were added, their street named as '
               'OpenStreetMap names it where it does; OpenStreetMap\'s addresses without a postcode '
               'were given the register\'s.')
    #: Whether its licence asks for the date of its data with the credit:
    #: a pack is not made without it.
    needs_date = False

    @classmethod
    def credit_of(cls, day):
        """
        The credit its licence asks for, word for word, of its data of
        ``day`` (a date, or None where it is not known): its ``credit``, which
        one whose licence puts the date in it fills in.
        """
        return cls.credit or cls.attribution

    @classmethod
    def path(cls):
        return os.path.join(get_data_dir(), 'registries', cls.file_name)

    @classmethod
    def data_date(cls, path):
        """
        The date of the data in the file at ``path``: the day it was
        downloaded, in UTC, unless it says. Not in the process's zone, which
        Django sets to its TIME_ZONE, America/Chicago where none is given.
        """
        return datetime.fromtimestamp(os.path.getmtime(path), timezone.utc).date()

    @classmethod
    def edition_date(cls, path, say=print):
        """
        The date of the data of the file at ``path``, as record_edition notes
        it: read before its points are, which another import may replace
        meanwhile. None where it cannot be told, said: no date is better
        than an import undone for want of one.
        """
        try:
            return cls.data_date(path)
        except Exception:
            pass
        try:
            # a file it cannot tell the date of: the day it was downloaded
            return Registry.data_date(path)
        except OSError as exc:
            say('  the date of its data cannot be told, and is not noted: {}'.format(exc))
            return None

    @classmethod
    def record_edition(cls, day):
        """
        Note in the database the date of the data its addresses there were
        added from (RegistryEdition): the index built of them carries it into
        its snapshot (registry_editions), for the pack's NOTICE. With the
        addresses, in their transaction. A ``day`` of None, where it cannot
        be told, forgets the one noted before, which is of the houses these
        replace.
        """
        from django.utils import timezone

        from ..models import RegistryEdition

        if day is None:
            RegistryEdition.objects.filter(code=cls.code).delete()
            return
        RegistryEdition.objects.update_or_create(
            code=cls.code, defaults={'data_date': day, 'read': timezone.now(), 'url': cls.url})

    @classmethod
    def edition(cls):
        """
        What record_edition noted in this database: ``{'data_date': date,
        'url': ...}``, or None where it noted nothing, or the database has no
        such table (repair-packs.sh opens one with no tables at all).
        """
        from django.db import DatabaseError

        from ..models import RegistryEdition

        try:
            return RegistryEdition.objects.filter(code=cls.code).values('data_date', 'url').first()
        except DatabaseError:
            return None

    @classmethod
    def ensure(cls, update=False, say=print):
        """
        The register's file, downloaded where it is not in the data directory,
        or again with ``update``: as an extract is, whole or not at all. And
        read far enough to know it can be (``check``), before the import of
        hours it is added after. A download is checked beside the file it
        would replace, and replaces it only once it can be read: a layer
        renamed or an error page served whole leaves the one that worked.
        """
        from ..utils.download import download_extract, sync_directory

        path = cls.path()
        if update or not os.path.exists(path):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            new = path + '.new'
            download_extract(cls.url, new, say=say, data_dir=get_data_dir())
            try:
                cls.check_download(new)
            except RegistryError as error:
                os.remove(new)
                raise RegistryError('{}{}'.format(error, ', and the one downloaded before is kept'
                                                  if os.path.exists(path) else '')) from error
            os.replace(new, path)
            sync_directory(path)
        cls.check(path)
        return path

    @classmethod
    def check(cls, path):
        """Raise RegistryError where the file at ``path`` cannot be read as the register."""

    @classmethod
    def check_download(cls, path):
        """check(), of a download before it replaces the file that worked: as far as it is worth."""
        cls.check(path)

    @classmethod
    def add_addresses(cls, importer, say=print):
        """Add to ``importer``'s country the addresses OSM does not have."""
        raise NotImplementedError


def known():
    """Every country's registers, by their codes."""
    from ..management.commands.importers import registry as importers

    return {registry.code: registry for importer in importers().values() for registry in importer.registries}


def importers_of(token):
    """The names of the importers of the pack of ``token`` -- pl, us-ca --, as the commands take them."""
    from ..management.commands.importers import registry as importers

    return sorted(name for name, importer in importers().items() if importer.index_token_for() == token)


def registers_of(token):
    """The registers the import of the pack of ``token`` -- pl, us-ca -- adds addresses from, by their codes."""
    from ..management.commands.importers import registry as importers

    found = {registry.code: registry for importer in importers().values()
             if importer.index_token_for() == token for registry in importer.registries}
    return [registry for _code, registry in sorted(found.items())]


def registry_editions():
    """
    What an index built of this database carries of the registers its
    addresses were added from, in its mapping's ``_meta``: ``{code:
    {'data_date': '2026-12-29'}}``, as the import noted them
    (RegistryEdition). With the index into its snapshot, and through a
    repair, which restores it and snapshots it again with no database.
    """
    from django.db import DatabaseError

    from ..models import RegistryEdition

    try:
        return {edition.code: {'data_date': edition.data_date.isoformat()}
                for edition in RegistryEdition.objects.order_by('code')}
    except DatabaseError:
        return {}


def exported_registries(indexes, client):
    """
    What the export of ``indexes`` puts in its snapshot's metadata of the
    registers its addresses were added from: ``{code: {'houses': n,
    'data_date': '2026-12-29' or None}}``, by the houses of each in the
    indexes, and the date of their data the indexes holding them carry
    (registry_editions) -- None where they carry none, or two. A pack says
    so of its own data, which neither its country's importer, nor a later
    import on the machine, nor the database the export happens to open can.
    """
    found = client.search(index=','.join(indexes), body={'size': 0, 'aggs': {'registries': {
        'terms': {'field': 'registry', 'size': 100},
        'aggs': {'indexes': {'terms': {'field': '_index', 'size': 100}}}}}})
    buckets = found.get('aggregations', {}).get('registries', {}).get('buckets', [])
    carried = {}
    if buckets:
        for index, mapping in client.indices.get_mapping(index=','.join(indexes)).items():
            meta = (mapping.get('mappings') or {}).get('_meta') or {}
            carried[index] = meta.get('registries') or {}
    held = {}
    for bucket in buckets:
        code = bucket['key']
        dates = {(carried.get(index['key']) or {}).get(code, {}).get('data_date')
                 for index in bucket.get('indexes', {}).get('buckets', [])}
        held[code] = {'houses': bucket['doc_count'],
                      'data_date': dates.pop() if len(dates) == 1 else None}
    return held


def snapshot_registries(token, name, client=None):
    """
    The registers the snapshot ``name`` of ``token`` says its data hold
    (exported_registries), from its metadata in the cluster; None where it
    says nothing, exported before it did.
    """
    from ..search.client import get_client
    from ..search.snapshots import repository_for

    client = client or get_client()
    repository, _ = repository_for(token)
    found = client.snapshot.get(repository=repository, snapshot=name)
    metadata = ((found.get('snapshots') or [{}])[0].get('metadata')) or {}
    registries = metadata.get('registries')
    return registries if isinstance(registries, dict) else None


#: What every pack says first: what it is derived from, and its licence.
OSM_NOTICE = """\
{name}: a pack of django-osm-locations

Derived from OpenStreetMap data, (c) OpenStreetMap contributors, and published
under the Open Database License (ODbL) 1.0:
https://opendatacommons.org/licenses/odbl/1-0/
See https://www.openstreetmap.org/copyright.
"""


class NoticeError(Exception):
    """A pack's NOTICE that cannot say what its licences ask it to."""


def pack_registers(token, registries=None):
    """
    ``[(registry, date of its data or None)]`` of a pack of ``token``: those
    whose houses its snapshot says it holds (snapshot_registries), with the
    dates it gives; where it says nothing, those its country's import adds
    addresses from, with none -- credited rather than left out unsaid.
    NoticeError where it holds a register this code does not know.
    """
    if registries is None:
        return [(registry, None) for registry in registers_of(token)]
    every = known()
    found = []
    for code in sorted(registries):
        registry = every.get(code)
        if registry is None:
            raise NoticeError('the pack holds houses of {}, a register this code does not know: '
                              'pack it with the code that built it'.format(code))
        day = (registries[code] or {}).get('data_date')
        found.append((registry, date.fromisoformat(day) if day else None))
    return found


def notice(token, name, registries=None):
    """
    The NOTICE of the pack ``name`` of ``token``: OSM's attribution, and for
    each register it holds houses of (pack_registers) the credit its licence
    asks for word for word, the licence, where its data are, what was done
    with them, and the date of its data, where the snapshot gives one.
    NoticeError where a register's licence asks for a date and there is none.
    """
    text = OSM_NOTICE.format(name=name)
    found = pack_registers(token, registries)
    if not found:
        return text
    text += '\nAddresses OpenStreetMap does not have were added from:\n'
    for registry, day in found:
        if day is None and registry.needs_date and registries is None:
            # a snapshot exported before they said which registers they hold,
            # whose houses of it, if any, cannot be credited as its licence asks
            raise NoticeError(
                '{} asks for the date of its data, and {} does not say which registers it holds, nor '
                'their dates: exported before 0.4.28, whose export wrote neither. Export it again '
                '(locations_export_snapshot, as repair-packs.sh does), which says so, or pack it with '
                'the code that built it'.format(registry.attribution, name))
        if day is None and registry.needs_date:
            raise NoticeError(
                '{} asks for the date of its data, and {} gives none: the export puts it in the snapshot '
                'from the database its addresses were added to, which noted it (locations_import, '
                'or locations_add_registry_addresses {})'.format(
                    registry.attribution, name, ' or '.join(importers_of(token)) or token))
        lines = ['', registry.title or registry.attribution,
                 '  Credit: {}'.format(registry.credit_of(day)),
                 '  Licence: {}'.format(registry.licence) + (', {}'.format(registry.licence_url)
                                                             if registry.licence_url else ''),
                 '  Data: {}'.format(registry.url)]
        if day is not None:
            lines.append('  Data as of: {}'.format(day.isoformat()))
        lines.append('  Changes: {}'.format(registry.changes))
        text += '\n'.join(lines) + '\n'
    return text


def credited(token, registries=None):
    """
    What the release notes of a pack of ``token`` -- pl, us-ca -- say of the
    registers it holds houses of (pack_registers): '' where it holds none.
    Where its snapshot does not say, those its country's import adds
    addresses from, and not those a database happens to hold, which a pack
    is made long after, or from another country's: a licence's credit is not
    left to what happens to be there to ask. One whose licence asks for
    the date of its data in every release (needs_date) is credited so too.
    """
    return '\n'.join('Addresses OSM does not have from {}{}: {}.'.format(
        registry.attribution, ' ("{}")'.format(registry.credit_of(day)) if registry.needs_date else '',
        registry.url) for registry, day in pack_registers(token, registries))
