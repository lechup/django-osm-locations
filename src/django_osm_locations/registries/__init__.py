"""
A country's own register of addresses, beside OSM's.

OSM's addresses are where somebody mapped them, and Poland's register holds
the houses nobody has mapped yet: 493,238 of PRG's 8,624,700 points had no
OSM address in the extract of 2026-12-26, 65,000 of them with none within
100 m. A register adds those, and gives a postcode to an OSM address that has
none; it changes nothing else OSM has, and OSM's row stands for the house
wherever both have it.

Finland's, Ryhti, holds more than OSM does: 1.1 million of its 1.9 million
addresses of 2026-12-29 were not among OSM's 853,588.

A country's importer names its registers (``BaseImporter.registries``). The
import downloads each with the extract, before anything is read, and adds its
addresses once OSM's are written; ``locations_add_registry_addresses`` adds
them again to a database already imported. LOCATIONS_REGISTRY_ADDRESSES =
False leaves every register out.
"""
import json
import os
import re
from datetime import date, datetime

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
    def path(cls):
        return os.path.join(get_data_dir(), 'registries', cls.file_name)

    @classmethod
    def data_date(cls, path):
        """The date of the data in the file at ``path``: the day it was downloaded, unless it says."""
        return datetime.fromtimestamp(os.path.getmtime(path)).date()

    @classmethod
    def edition_path(cls):
        return cls.path() + '.edition.json'

    @classmethod
    def record_edition(cls, path, say=print):
        """
        Note what of it the import added addresses from, beside the file: a
        pack's NOTICE says so, made after the database it was added to is
        gone. Written whole or not at all; where it cannot be, said, and the
        addresses added stay.
        """
        try:
            day = cls.data_date(path)
        except Exception:
            # a file it cannot tell the date of: the day it was downloaded
            day = Registry.data_date(path)
        record = {'code': cls.code, 'data_date': day.isoformat(),
                  'read': datetime.now().isoformat(timespec='seconds'), 'url': cls.url}
        new = cls.edition_path() + '.new'
        try:
            with open(new, 'w') as file:
                json.dump(record, file)
            os.replace(new, cls.edition_path())
        except OSError as exc:
            say('  the date of its data could not be noted for the NOTICE of its pack: {}'.format(exc))

    @classmethod
    def edition(cls):
        """
        What record_edition noted: ``{'data_date': date, 'read': datetime,
        ...}``, or None where it noted nothing.
        """
        try:
            with open(cls.edition_path()) as file:
                record = json.load(file)
            record['data_date'] = date.fromisoformat(record['data_date'])
            record['read'] = datetime.fromisoformat(record['read'])
            return record
        except (OSError, ValueError, KeyError, TypeError):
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
                cls.check(new)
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


#: A pack's name ends in the day it was made: pl-2026-12-17, us-ca-2026-10-18.
PACK_DATE = re.compile(r'-(\d{4}-\d{2}-\d{2})$')


def pack_date(name):
    """The day the pack ``name`` was made, as its name says; None where it says none."""
    found = PACK_DATE.search(name or '')
    try:
        return date.fromisoformat(found.group(1)) if found else None
    except ValueError:
        return None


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


def notice(token, name):
    """
    The NOTICE of the pack ``name`` of ``token``: OSM's attribution, and for
    each register its import adds addresses from the credit its licence asks
    for word for word, the licence, where its data are, what was done with
    them, and the date of the data the import read (Registry.edition), where
    it noted one. Not one noted after the day the pack was made, which is
    another import's, of other data. NoticeError where a register's licence
    asks for a date and there is none.
    """
    text = OSM_NOTICE.format(name=name)
    found = registers_of(token)
    if not found:
        return text
    made = pack_date(name)
    text += '\nAddresses OpenStreetMap does not have were added from:\n'
    for registry in found:
        edition = registry.edition()
        if edition is not None and made is not None and edition['read'].date() > made:
            edition = None
        if edition is None and registry.needs_date:
            raise NoticeError(
                '{} asks for the date of its data, and no import on this machine noted the date of the data of {}: '
                'the import notes it as it adds the addresses (locations_import, '
                'or locations_add_registry_addresses {})'.format(
                    registry.attribution, name, ' or '.join(importers_of(token)) or token))
        lines = ['', registry.title or registry.attribution,
                 '  Credit: {}'.format(registry.credit or registry.attribution),
                 '  Licence: {}'.format(registry.licence) + (', {}'.format(registry.licence_url)
                                                             if registry.licence_url else ''),
                 '  Data: {}'.format(registry.url)]
        if edition is not None:
            lines.append('  Data as of: {}'.format(edition['data_date'].isoformat()))
        lines.append('  Changes: {}'.format(registry.changes))
        text += '\n'.join(lines) + '\n'
    return text


def pack_notice(directory, token, name):
    """
    The NOTICE of the pack ``name`` made of the snapshot in ``directory``:
    the one it brings where it was unpacked there to be packed again
    (repair-packs.sh), which says what it said of the data, whatever was
    imported since; otherwise notice(). Not one of another pack -- one
    loaded to be judged against this, or one before it --, which names
    another on its first line.
    """
    try:
        with open(os.path.join(directory, 'NOTICE'), encoding='utf-8') as file:
            text = file.read()
    except (OSError, UnicodeDecodeError):
        text = ''
    if text.startswith(OSM_NOTICE.format(name=name).split('\n', 1)[0] + '\n'):
        return text
    return notice(token, name)


def credited(token):
    """
    What the release notes of a pack of ``token`` -- pl, us-ca -- say of the
    registers its country's import adds addresses from: '' where it adds
    none. By the country and not by a database, which a pack is made long
    after, or from another country's: a licence's credit is not left to
    what happens to be there to ask.
    """
    return '\n'.join('Addresses OSM does not have from {}: {}.'.format(registry.attribution, registry.url)
                     for registry in registers_of(token))
