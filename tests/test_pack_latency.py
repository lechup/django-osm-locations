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


def check(path, search_p95, failed=0, n=688, errors=0):
    rows = [{'area': 'listing', 'check': 'total', 'q': 'places', 'ok': True}]
    rows += [{'area': 'cities', 'check': 'name', 'q': 'x', 'ok': False}] * failed
    rows += [{'area': 'data', 'check': 'shared', 'q': 'y', 'ok': None}]
    rows += [{'area': 'latency', 'check': 'search', 'q': None, 'ok': None,
              'detail': {'n': n, 'p50': 45.0, 'p95': search_p95, 'max': 4207.8, 'errors': errors}}]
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
    # 410.1 / 273.4 is 1.5000000000000002 as a float: 1.50x as the table says
    (273.4, 410.1, 0, '1.50x (273.4 -> 410.1 ms), at most 1.5x: within'),
    (250.2, 375.3, 0, 'within'),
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


@pytest.mark.parametrize('old, new, why', [
    ({'n': 686, 'p95': 300.0}, {'n': 40, 'p95': 200.0}, '686 -> 40 answers, more than 10% apart'),
    # a search the cluster fails is answered fast: 503s lower the p95
    ({'n': 686, 'p95': 300.0, 'errors': 0}, {'n': 686, 'p95': 200.0, 'errors': 230}, 'errors 0 -> 230'),
    # cut at the 10 s limit, the old pack's raise its p95: as unlike
    ({'n': 686, 'p95': 10000.0, 'errors': 40}, {'n': 686, 'p95': 1400.0, 'errors': 0}, 'errors 40 -> 0'),
    # as many in both: the p95 is the limit's in both, whatever the rest
    ({'n': 686, 'p95': 10000.0, 'errors': 40}, {'n': 686, 'p95': 10000.0, 'errors': 40}, 'errors 40 -> 40'),
])
def test_what_is_not_judged(pl, old, new, why):
    status, line = pl.judge({'search': old}, {'search': new}, 1.5)
    assert status == pl.NOT_MEASURED and line.endswith(why)


def test_a_few_answers_apart_are_judged(pl):
    assert pl.judge({'search': {'n': 686, 'p95': 100.0, 'errors': 0}},
                    {'search': {'n': 650, 'p95': 120.0}}, 1.5)[0] == pl.WITHIN


def test_a_pack_too_small_to_judge_passes(pl):
    # the Vatican: 7 search answers in a few ms (the user's rule, 2026-12-25)
    status, line = pl.judge({'search': {'n': 7, 'p95': 3.0}}, {'search': {'n': 7, 'p95': 9.0}}, 1.5)
    assert status == pl.WITHIN
    assert line == 'Search p95 passed, not judged: 7 -> 7 answers, fewer than 20 (3.0 -> 9.0 ms)'
    # but not with errors, nor with answers apart
    assert pl.judge({'search': {'n': 7, 'p95': 3.0}}, {'search': {'n': 7, 'p95': 3.0, 'errors': 1}}, 1.5)[0] \
        == pl.NOT_MEASURED
    assert pl.judge({'search': {'n': 7, 'p95': 3.0}}, {'search': {'n': 3, 'p95': 3.0}}, 1.5)[0] == pl.NOT_MEASURED


@pytest.mark.parametrize('old, new, status, said', [
    # li against itself, the other way round: noise, not a slower pack
    (27.0, 40.9, 0, '1.51x (27.0 -> 40.9 ms), at most 1.5x, but 13.9 ms slower, under 50: within'),
    (100.0, 149.9, 0, '1.50x'),
    (100.0, 160.0, 1, '1.60x (100.0 -> 160.0 ms), at most 1.5x, and 60.0 ms slower: SLOWER'),
    (20.0, 70.0, 1, '3.50x (20.0 -> 70.0 ms), at most 1.5x, and 50.0 ms slower: SLOWER'),
])
def test_slower_by_less_than_the_ms_allowed_passes(pl, tmp_path, capsys, old, new, status, said):
    paths = [check(tmp_path / 'api-old.jsonl', old), check(tmp_path / 'api-new.jsonl', new)]
    assert pl.main(['--search-p95-at-most', '1.5', '--search-p95-ms-allowed', '50'] + paths) == status
    assert said in capsys.readouterr().out


def test_without_an_allowance_nothing_passes_past_the_ratio(pl):
    # a run asking for a speed-up: 0.95x past 0.9x is slower, though by -5 ms
    status, line = pl.judge({'search': {'n': 686, 'p95': 100.0}}, {'search': {'n': 686, 'p95': 95.0}}, 0.9)
    assert status == pl.SLOWER and line.endswith('at most 0.9x: SLOWER')
