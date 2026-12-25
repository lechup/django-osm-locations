"""
The API's answer times of two checks of a pack side by side, as Markdown:

    python3 scripts/pack_latency.py check/api-old.jsonl check/api-new.jsonl

Each check ends with a latency row per endpoint (quality.api_check): how many
answers, and the median, the 95th percentile and the slowest of them, in ms.
What the pack-check workflow writes into its summary. Standard library only.
"""
import json
import sys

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


def main(argv=None):
    old_path, new_path = (sys.argv[1:] if argv is None else argv)[:2]
    (old, old_failed), (new, new_failed) = read(old_path), read(new_path)
    sys.stdout.write('### Answer times, old -> new\n\n')
    sys.stdout.write('API failures: {} -> {}\n\n'.format(old_failed, new_failed))
    sys.stdout.write(table(old, new))
    return 0


if __name__ == '__main__':
    sys.exit(main())
