"""
scripts/pack_latency.py: the answer times of two checks, side by side.
"""
import importlib.util
import json
import os

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))


@pytest.fixture(scope='module')
def pl():
    path = os.path.join(HERE, '..', 'scripts', 'pack_latency.py')
    spec = importlib.util.spec_from_file_location('pack_latency', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def check(path, search_p95, failed=0):
    rows = [{'area': 'listing', 'check': 'total', 'q': 'places', 'ok': True}]
    rows += [{'area': 'cities', 'check': 'name', 'q': 'x', 'ok': False}] * failed
    rows += [{'area': 'data', 'check': 'shared', 'q': 'y', 'ok': None}]
    rows += [{'area': 'latency', 'check': 'search', 'q': None, 'ok': None,
              'detail': {'n': 688, 'p50': 45.0, 'p95': search_p95, 'max': 4207.8}}]
    path.write_text(''.join(json.dumps(r) + '\n' for r in rows))
    return str(path)


def test_the_two_checks_side_by_side(pl, tmp_path, capsys):
    pl.main([check(tmp_path / 'api-old.jsonl', 273.3, failed=2), check(tmp_path / 'api-new.jsonl', 348.3, failed=3)])
    out = capsys.readouterr().out
    assert 'API failures: 2 -> 3' in out
    assert '| search | 688 -> 688 | 45.0 -> 45.0 | 273.3 -> 348.3 | 1.27x | 4207.8 -> 4207.8 |' in out


def test_an_endpoint_one_check_lacks(pl):
    found = pl.table({'search': {'n': 1, 'p50': 1, 'p95': 2, 'max': 3}}, {})
    assert '| search | 1 -> - | 1 -> - | 2 -> - | - | 3 -> - |' in found
    assert pl.ratio(0, 5) == '-'


@pytest.mark.parametrize('old, new, status, said', [
    (100.0, 150.0, 0, '1.50x (100.0 -> 150.0 ms), at most 1.5x: within'),
    (108.4, 108.2, 0, '1.00x'),
    (100.0, 151.0, 1, '1.51x (100.0 -> 151.0 ms), at most 1.5x: SLOWER'),
])
def test_the_new_search_is_judged_against_the_old(pl, tmp_path, capsys, old, new, status, said):
    paths = [check(tmp_path / 'api-old.jsonl', old), check(tmp_path / 'api-new.jsonl', new)]
    assert pl.main(['--search-p95-at-most', '1.5'] + paths) == status
    assert said in capsys.readouterr().out


def test_a_check_without_search_is_not_judged(pl):
    status, line = pl.judge({'search': {'p95': 100.0}}, {'places': {'p95': 3.0}}, 1.5)
    assert status == pl.NOT_MEASURED and 'not judged' in line
    assert pl.judge({}, {'search': {'p95': 1.0}}, 1.5)[0] == pl.NOT_MEASURED


def test_not_judged_unless_asked(pl, tmp_path, capsys):
    assert pl.main([check(tmp_path / 'a.jsonl', 100.0), check(tmp_path / 'b.jsonl', 900.0)]) == 0
    assert 'Search p95' not in capsys.readouterr().out
