"""
How many documents each index of the loaded pack holds, counted as the API
counts them: one per address, street or place.

The restores' table, ``_cat/indices``, gives Lucene's documents, and every
entry of a document's nested ``ancestry`` is one of those: an address five
levels deep is six. So a path one level shorter looked like documents lost.
mk-2026-12-11 was held on "addresses down 8.8%" with 76 addresses more than
mk-2026-10-19: 6,370 Skopje addresses had lost a wrong "Општина Центар" from
their path. az-2026-12-08 was held the same way.

``locations_check_pack`` writes ``documents-<which>.json`` beside its
results, while the pack is loaded; the judge and quality.json read it.
"""
import json
import os


def path(here, which):
    return os.path.join(here, 'documents-{}.json'.format(which))


def count(client=None, prefix=None):
    """index -> documents, for each index loaded under the prefix; a US state's pack has no countries."""
    from ..search.client import get_client, get_index_prefix
    from ..search.indexes import INDEXES

    client = client or get_client(timeout=120)
    prefix = prefix or get_index_prefix()
    out = {}
    for name, index in INDEXES.items():
        alias = index.alias(prefix)
        if client.indices.exists(index=alias):
            out[name] = int(client.count(index=alias)['count'])
    return out


def write(here, which, **kwargs):
    with open(path(here, which), 'w', encoding='utf-8') as f:
        json.dump(count(**kwargs), f, indent=1, sort_keys=True)
        f.write('\n')
    return path(here, which)


def read(here, which):
    """What ``write`` wrote, or None where the check did not run."""
    try:
        with open(path(here, which), encoding='utf-8') as f:
            return json.load(f)
    except FileNotFoundError:
        return None
