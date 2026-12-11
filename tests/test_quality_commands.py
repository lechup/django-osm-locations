"""
The commands the queue runs to check a pack: what each writes, and how the
judge's verdict comes out.
"""
import gzip
import json

import pytest
from django.core.management import call_command

from django_osm_locations.quality import dump

from .quality_check_dir import ISO, NEW, OLD, api_rows, write_check_dir


class TestComparePacks:
    def compare(self, here, *more):
        call_command('locations_compare_packs', ISO, OLD, NEW, here, '--commit', 'a' * 40, *more)

    def test_publish_writes_the_verdict_and_quality(self, tmp_path, capsys):
        here = write_check_dir(tmp_path)
        verdicts = tmp_path / 'verdicts.jsonl'
        self.compare(here, '--verdicts', str(verdicts))
        assert capsys.readouterr().out.startswith('PUBLISH ba-2026-12-07: ')
        [verdict] = [json.loads(line) for line in verdicts.read_text().splitlines()]
        assert (verdict['new'], verdict['publish']) == (NEW, True)
        quality = json.loads((tmp_path / 'quality.json').read_text())
        assert quality['commit'] == 'a' * 40
        assert quality['compared_with']['verdict'] == 'publish'

    def test_hold_exits_one(self, tmp_path, capsys):
        new = api_rows()
        new[3] = dict(new[3], ok=False)
        here = write_check_dir(tmp_path, api_new=new)
        with pytest.raises(SystemExit) as exited:
            self.compare(here)
        assert exited.value.code == 1
        assert capsys.readouterr().out.startswith('HOLD ba-2026-12-07: API cities fails 0 -> 1')
        assert json.loads((tmp_path / 'quality.json').read_text())['compared_with']['verdict'] == 'hold'

    def test_quality_elsewhere_and_its_version(self, tmp_path):
        here = write_check_dir(tmp_path)
        self.compare(here, '--quality', str(tmp_path / 'q.json'), '--built-with', '0.4.8')
        assert json.loads((tmp_path / 'q.json').read_text())['built_with'] == '0.4.8'

    def test_the_version_running_by_default(self, tmp_path):
        import django_osm_locations

        here = write_check_dir(tmp_path)
        self.compare(here)
        assert json.loads((tmp_path / 'quality.json').read_text())['built_with'] == django_osm_locations.__version__


class TestCheckPack:
    @pytest.fixture(autouse=True)
    def counted(self, monkeypatch):
        """The documents of a loaded pack, as OpenSearch would count them."""
        from django_osm_locations.quality import documents

        monkeypatch.setattr(documents, 'count', lambda **k: {'addresses': 13079, 'streets': 4683})

    def test_both_checks_into_the_directory_with_their_samples(self, tmp_path, monkeypatch):
        from django_osm_locations.quality import api_check, search_check

        calls = []
        monkeypatch.setattr(api_check, 'run', lambda *a, **k: calls.append(('api', a, k)))
        monkeypatch.setattr(search_check, 'run', lambda *a, **k: calls.append(('search', a, k)))
        call_command('locations_check_pack', 'ba', 'old', '--dir', str(tmp_path))
        assert calls == [
            ('api', ('ba', str(tmp_path / 'api-old.jsonl')),
             {'samples_path': str(tmp_path / 'samples-api.json'), 'strict_city': True}),
            ('search', ('ba', str(tmp_path / 'search-old.jsonl')),
             {'samples_path': str(tmp_path / 'samples-search.json'), 'strict_city': True}),
        ]

    def test_one_of_them_drawn_afresh(self, tmp_path, monkeypatch):
        from django_osm_locations.quality import api_check, search_check

        calls = []
        monkeypatch.setattr(api_check, 'run', lambda *a, **k: calls.append(('api', k)))
        monkeypatch.setattr(search_check, 'run', lambda *a, **k: calls.append(('search', k)))
        call_command('locations_check_pack', 'ba', 'new', '--dir', str(tmp_path), '--only', 'search',
                     '--no-samples', '--loose-city')
        assert calls == [('search', {'samples_path': None, 'strict_city': False})]

    def test_and_the_documents_of_the_pack(self, tmp_path, monkeypatch):
        """Whichever check runs: the queue runs them one at a time, the pack loaded for both."""
        from django_osm_locations.quality import api_check

        monkeypatch.setattr(api_check, 'run', lambda *a, **k: None)
        call_command('locations_check_pack', 'ba', 'new', '--dir', str(tmp_path), '--only', 'api')
        assert json.loads((tmp_path / 'documents-new.json').read_text()) == {'addresses': 13079, 'streets': 4683}


class FakeClient:
    """search with a scroll, as opensearch-py answers it, over a few documents per index."""

    def __init__(self, docs):
        self.docs, self.pages, self.cleared = docs, {}, []

    def search(self, index, scroll, body):
        name = index.split('-', 1)[1]
        hits = [{'_source': d} for d in self.docs.get(name, [])]
        self.pages[name] = [hits[:1], hits[1:], []]
        return self.scroll(scroll_id=name, scroll=scroll)

    def scroll(self, scroll_id, scroll):
        return {'_scroll_id': scroll_id, 'hits': {'hits': self.pages[scroll_id].pop(0)}}

    def clear_scroll(self, scroll_id):
        self.cleared.append(scroll_id)


class TestDump:
    DOCS = {'places': [{'name': 'Sarajevo', 'slug': 'sarajevo',
                        'ancestry': [{'level': 'country', 'name': 'Bosna i Hercegovina', 'slug': 'bih'}]},
                       {'name': 'Tuzla', 'slug': 'tuzla', 'ancestry': []}],
            'country-subareas': [{'name': 'Republika Srpska', 'slug': 'rs', 'ancestry': None}]}

    def test_every_document_small_with_its_index(self, tmp_path):
        client = FakeClient(self.DOCS)
        with open(str(tmp_path / 'dump.jsonl'), 'w') as out:
            written = dump.dump(out, client=client, prefix='locations')
        assert written == {'places': 2, 'place-subareas': 0, 'country-subareas': 1}
        lines = [json.loads(line) for line in (tmp_path / 'dump.jsonl').read_text().splitlines()]
        assert lines[0] == {'name': 'Sarajevo', 'slug': 'sarajevo', 'index': 'places',
                            'ancestry': [['country', 'Bosna i Hercegovina', 'bih']]}
        assert lines[2]['index'] == 'country-subareas'
        assert client.cleared == ['places', 'place-subareas', 'country-subareas']

    def test_the_command_gzips(self, tmp_path, monkeypatch):
        from django_osm_locations.management.commands import locations_dump_pack

        monkeypatch.setattr(locations_dump_pack, 'dump', lambda out: out.write('{"a": 1}\n') and {'places': 1})
        call_command('locations_dump_pack', str(tmp_path / 'x.jsonl.gz'))
        with gzip.open(str(tmp_path / 'x.jsonl.gz'), 'rt') as f:
            assert f.read() == '{"a": 1}\n'
