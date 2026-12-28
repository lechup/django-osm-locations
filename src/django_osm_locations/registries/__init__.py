"""
A country's own register of addresses, beside OSM's.

OSM's addresses are where somebody mapped them, and Poland's register holds
the houses nobody has mapped yet: 493,238 of PRG's 8,624,700 points had no
OSM address in the extract of 2026-12-26, 65,000 of them with none within
100 m. A register adds those, and gives a postcode to an OSM address that has
none; it changes nothing else OSM has, and OSM's row stands for the house
wherever both have it.

A country's importer names its registers (``BaseImporter.registries``). The
import downloads each with the extract, before anything is read, and adds its
addresses once OSM's are written; ``locations_add_registry_addresses`` adds
them again to a database already imported. LOCATIONS_REGISTRY_ADDRESSES =
False leaves every register out.
"""
import os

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

    @classmethod
    def path(cls):
        return os.path.join(get_data_dir(), 'registries', cls.file_name)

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


def credited(token):
    """
    What the release notes of a pack of ``token`` -- pl, us-ca -- say of the
    registers its country's import adds addresses from: '' where it adds
    none. By the country and not by a database, which a pack is made long
    after, or from another country's: a licence's credit is not left to
    what happens to be there to ask.
    """
    from ..management.commands.importers import registry as importers

    found = {registry.code: registry for importer in importers().values()
             if importer.index_token_for() == token for registry in importer.registries}
    return '\n'.join('Addresses OSM does not have from {}: {}.'.format(registry.attribution, registry.url)
                     for _code, registry in sorted(found.items()))
