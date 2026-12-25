"""
The API's answer times of two checks of a pack side by side, as Markdown:

    python3 scripts/pack_latency.py check/api-old.jsonl check/api-new.jsonl
    python3 scripts/pack_latency.py --search-p95-at-most 1.5 check/api-old.jsonl check/api-new.jsonl

Each check ends with a latency row per endpoint (quality.api_check): how many
answers, and the median, the 95th percentile and the slowest of them, in ms.
What the pack-check workflow writes into its summary. Standard library only.

With ``--search-p95-at-most``, the new pack's search p95 is judged against
the old one's: exit 1 when it is more than that many times slower, 2 when the
two checks do not both measure it. Only search: it is asked hundreds of times
a check (686 in Germany's), where the other endpoints' few answers moved by a
quarter between two runs of one pack. The rest is in the table.
"""
import argparse
import json
import sys

#: Exit statuses of a judged comparison.
WITHIN, SLOWER, NOT_MEASURED = 0, 1, 2

KEYS = ('n', 'p50', 'p95', 'max')


def read(path):
    """``({endpoint: {n, p50, p95, max}}, failures)`` of one check's rows."""
    times, failed = {}, 0
    with open(path, encoding='utf-8') as f:
        for line in f:
            row = json.loads(line)
            if row.get('area') == 'latency':
                times[row['check']] = row['detail']
            elif row.get('ok') is False:
                failed += 1
    return times, failed


def ratio(old, new):
    """new / old, as ``1.25x``; '-' where either is missing or the old is 0."""
    if not old or new is None:
        return '-'
    return '{:.2f}x'.format(new / old)


def table(old, new):
    lines = ['| endpoint | answers | p50 ms | p95 ms | p95 new/old | max ms |',
             '|---|---|---|---|---|---|']
    for endpoint in sorted(set(old) | set(new)):
        a, b = old.get(endpoint, {}), new.get(endpoint, {})
        pair = {key: '{} -> {}'.format(a.get(key, '-'), b.get(key, '-')) for key in KEYS}
        lines.append('| {} | {n} | {p50} | {p95} | {} | {max} |'.format(
            endpoint, ratio(a.get('p95'), b.get('p95')), **pair))
    return '\n'.join(lines) + '\n'


def judge(old, new, at_most):
    """``(status, line)``: the new search p95 against ``at_most`` times the old one's."""
    a, b = (old.get('search') or {}).get('p95'), (new.get('search') or {}).get('p95')
    if not a or b is None:
        return NOT_MEASURED, 'Search p95 not measured in both checks ({} -> {} ms): not judged'.format(
            a if a is not None else '-', b if b is not None else '-')
    times = b / a
    status = WITHIN if times <= at_most else SLOWER
    return status, 'Search p95 new/old: {:.2f}x ({} -> {} ms), at most {}x: {}'.format(
        times, a, b, at_most, 'within' if status == WITHIN else 'SLOWER')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument('old')
    parser.add_argument('new')
    parser.add_argument('--search-p95-at-most', type=float, metavar='TIMES',
                        help="judge the new pack's search p95 against this many times the old one's")
    args = parser.parse_args(argv)
    (old, old_failed), (new, new_failed) = read(args.old), read(args.new)
    sys.stdout.write('### Answer times, old -> new\n\n')
    sys.stdout.write('API failures: {} -> {}\n\n'.format(old_failed, new_failed))
    sys.stdout.write(table(old, new))
    if args.search_p95_at_most is None:
        return 0
    status, line = judge(old, new, args.search_p95_at_most)
    sys.stdout.write('\n**{}**\n'.format(line))
    return status


if __name__ == '__main__':
    sys.exit(main())
