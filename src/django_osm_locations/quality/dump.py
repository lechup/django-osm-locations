"""
A loaded pack's places, place subareas and country subareas, small, as JSON
lines: what the GeoNames check looks for a town in, and what the registry
scans read. Run by ``locations_dump_pack``; it was ``dump_pack.py`` beside the
run.
"""
import json

from ..search.client import get_client, get_index_prefix

INDEXES = ('places', 'place-subareas', 'country-subareas')
FIELDS = ['id', 'type', 'name', 'names', 'slug', 'center', 'bbox', 'area', 'population', 'osm', 'admin_level',
          'ancestry', 'twin_of', 'seat']


def flat(source, index):
    """One document as a line: its index, and its ancestry as [level, name, slug]."""
    source = dict(source, index=index)
    source['ancestry'] = [[e.get('level'), e.get('name'), e.get('slug')] for e in source.get('ancestry') or []]
    return source


def dump(out, client=None, prefix=None, page=5000):
    """Write every document of INDEXES to the file ``out``; how many of each, by index."""
    client = client or get_client(timeout=120)
    prefix = prefix or get_index_prefix()
    written = {}
    for index in INDEXES:
        res = client.search(index='{}-{}'.format(prefix, index), scroll='2m',
                            body={'size': page, '_source': FIELDS, 'sort': ['_doc']})
        n = 0
        while res['hits']['hits']:
            for hit in res['hits']['hits']:
                out.write(json.dumps(flat(hit['_source'], index), ensure_ascii=False) + '\n')
                n += 1
            res = client.scroll(scroll_id=res['_scroll_id'], scroll='2m')
        client.clear_scroll(scroll_id=res['_scroll_id'])
        written[index] = n
    return written
