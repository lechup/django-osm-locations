"""
A pack's quality.json on its release: the table its notes carry, and the asset.
"""
import importlib.util
import json
import os

import pytest

from django_osm_locations.quality import report
from django_osm_locations.quality.judge import judge

from .quality_check_dir import ISO, NEW, OLD, api_rows, write_check_dir

HERE = os.path.dirname(os.path.abspath(__file__))


@pytest.fixture(scope='module')
def pq():
    path = os.path.join(HERE, '..', 'scripts', 'pack_quality.py')
    spec = importlib.util.spec_from_file_location('pack_quality', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def quality(tmp_path, **parts):
    here = write_check_dir(tmp_path, **parts)
    return report.build(ISO, OLD, NEW, here, judge(ISO, OLD, NEW, here), built_with='0.4.8')


class TestTheNotes:
    def test_the_new_pack_against_the_old(self, pq, tmp_path):
        text = pq.notes(quality(tmp_path))
        assert '| | ba-2026-11-21 | ba-2026-12-07 |' in text
        assert '| places | 49,144 | 60,686 |' in text
        assert '| GeoNames towns found | 95.0% | 97.0% |' in text
        assert '| API checks failed | 0 of 37 | 0 of 37 |' in text
        assert '| municipalities cover |  | 99.97% |' in text
        assert 'Passed the checks.' in text

    def test_held_and_published_on_the_word(self, pq, tmp_path):
        new = api_rows()
        new[3] = dict(new[3], ok=False)
        found = pq.users_word(quality(tmp_path, api_new=new))
        text = pq.notes(found)
        assert 'Held by the checks: API cities fails 0 -> 1.' in text
        assert "Published on the maintainer's word." in text

    def test_what_was_not_measured_is_left_blank(self, pq, tmp_path):
        text = pq.notes(quality(tmp_path, cov=False, api_old=False))
        assert '| API checks failed |  | 0 of 37 |' in text
        assert '| regions cover' not in text

    def test_a_backfilled_line_renders_too(self, pq):
        line = {'pack': 'pl-2026-11-29', 'counts': {'places': 2}, 'geonames': {'found_pct': 99.5},
                'api': {'judged': 1147, 'fails': 5}, 'search': None, 'coverage': None,
                'compared_with': {'pack': 'pl-2026-11-26', 'verdict': 'publish', 'hold': []}}
        assert '| API checks failed |  | 5 of 1147 |' in pq.notes(line)


class TestTheFile:
    def test_marked_published_on_the_users_word(self, pq, tmp_path):
        path = str(tmp_path / 'quality.json')
        report.write(quality(tmp_path), path)
        pq.main(['users-word', path])
        assert json.load(open(path))['compared_with']['published_on_users_word'] is True

    def test_uploaded_as_quality_json_whatever_it_is_called(self, pq, tmp_path, monkeypatch):
        path = tmp_path / 'ba-quality.json'
        path.write_text('{}')
        ran = []
        monkeypatch.setattr(pq.subprocess, 'run', lambda args, check: ran.append(
            (args, os.path.basename(args[-1]), open(args[-1]).read())))
        pq.main(['upload', 'ba-2026-12-07', str(path)])
        [(args, name, content)] = ran
        assert args[:6] == ['gh', 'release', 'upload', 'ba-2026-12-07', '-R', 'lechup/django-osm-locations']
        assert (name, content) == ('quality.json', '{}')
