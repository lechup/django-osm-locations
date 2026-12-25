"""
The API's answer times of two checks of a pack side by side, as Markdown:

    python3 scripts/pack_latency.py check/api-old.jsonl check/api-new.jsonl
    python3 scripts/pack_latency.py --search-p95-at-most 1.5 --search-p95-ms-allowed 50 \
        check/api-old.jsonl check/api-new.jsonl

Each check ends with a latency row per endpoint (quality.api_check): how many
answers, and the median, the 95th percentile and the slowest of them, in ms.
What the pack-check workflow writes into its summary. Standard library only.

With ``--search-p95-at-most``, the new pack's search p95 is judged against
the old one's: exit 1 when it is more than that many times slower (as the
table rounds it) -- and, with ``--search-p95-ms-allowed``, when it is also
that many ms slower or more: a small pack's p95 of 30 to 50 ms moved between
0.66x and 1.15x in seven runs of one pack, and 27 -> 41 ms is 1.52x and
nothing anyone would notice (the user's rule, 2026-12-25). Where either check has fewer than MIN_ANSWERS search
answers, there is nothing to judge -- the Vatican's 7 are answered in a few
ms -- and it passes, saying so (the user's rule, 2026-12-25), unless it has
an error or its numbers of answers are apart, which are tested first and
fail it as they do any pack. Exit 2 when it is not judged:

- either check has no search time;
- their numbers of answers differ by more than ANSWERS_APART of the old one's
  (both ask the old pack's samples: 686 and 686 in Germany's two runs);
- a search answered with an error in either check (500 and up, or not
  answered whole by the cluster: cut at the time limit, some shards failed,
  a request that raised): errors come back at other times than whole
  answers -- sooner, or at the limit -- and a p95 beside them is theirs.

Only search: it is asked hundreds of times a check, where the other
endpoints' few answers moved by a quarter between two runs of one pack. The
rest is in the table.
"""
import argparse
import json
import sys

#: Exit statuses of a judged comparison.
WITHIN, SLOWER, NOT_MEASURED = 0, 1, 2

#: Fewer search answers than this, and their p95 is their slowest few: passed, not judged.
MIN_ANSWERS = 20

#: The most the two checks' numbers of search answers may differ by, of the old one's.
ANSWERS_APART = 0.1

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


def judge(old, new, at_most, ms_allowed=0):
    """
    ``(status, line)``: the new search p95 against ``at_most`` times the old
    one's; slower by less than ``ms_allowed`` ms is within whatever the ratio.
    """
    so, sn = old.get('search') or {}, new.get('search') or {}
    a, b = so.get('p95'), sn.get('p95')
    na, nb = so.get('n') or 0, sn.get('n') or 0
    ea, eb = so.get('errors') or 0, sn.get('errors') or 0

    def not_judged(why):
        return NOT_MEASURED, 'Search p95 not judged: {}'.format(why)

    if not a or b is None:
        return not_judged('not measured in both checks ({} -> {} ms)'.format(
            a if a is not None else '-', b if b is not None else '-'))
    if ea or eb:
        return not_judged('errors {} -> {}'.format(ea, eb))
    if abs(nb - na) > ANSWERS_APART * na:
        return not_judged('{} -> {} answers, more than {:.0%} apart'.format(na, nb, ANSWERS_APART))
    if min(na, nb) < MIN_ANSWERS:
        return WITHIN, 'Search p95 passed, not judged: {} -> {} answers, fewer than {} ({} -> {} ms)'.format(
            na, nb, MIN_ANSWERS, a, b)
    # as the table says it: 273.4 -> 410.1 ms is 1.50x, not 1.5000000000000002
    times, slower = round(b / a, 2), round(b - a, 1)
    said = 'Search p95 new/old: {:.2f}x ({} -> {} ms), at most {}x'.format(times, a, b, at_most)
    if times <= at_most:
        return WITHIN, said + ': within'
    if ms_allowed and slower < ms_allowed:
        return WITHIN, said + ', but {} ms slower, under {:g}: within'.format(slower, ms_allowed)
    return SLOWER, said + (', and {} ms slower: SLOWER'.format(slower) if ms_allowed else ': SLOWER')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument('old')
    parser.add_argument('new')
    parser.add_argument('--search-p95-at-most', type=float, metavar='TIMES',
                        help="judge the new pack's search p95 against this many times the old one's")
    parser.add_argument('--search-p95-ms-allowed', type=float, default=0, metavar='MS',
                        help='slower by less than this many ms passes, whatever the ratio')
    args = parser.parse_args(argv)
    (old, old_failed), (new, new_failed) = read(args.old), read(args.new)
    sys.stdout.write('### Answer times, old -> new\n\n')
    sys.stdout.write('API failures: {} -> {}\n\n'.format(old_failed, new_failed))
    sys.stdout.write(table(old, new))
    if args.search_p95_at_most is None:
        return 0
    status, line = judge(old, new, args.search_p95_at_most, args.search_p95_ms_allowed)
    sys.stdout.write('\n**{}**\n'.format(line))
    return status


if __name__ == '__main__':
    sys.exit(main())
