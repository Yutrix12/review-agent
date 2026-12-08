"""Working with intervals of numbers, given as (start, end) pairs with start <= end."""


def merge_intervals(intervals):
    """Merge overlapping intervals.

    Intervals may come in any order. Returns a new list of non-overlapping intervals sorted
    by start. Intervals that touch (one ends where the next starts) are merged.

    >>> merge_intervals([(1, 3), (2, 6), (8, 10), (15, 18)])
    [(1, 6), (8, 10), (15, 18)]
    >>> merge_intervals([(1, 4), (4, 5)])
    [(1, 5)]
    """
    merged = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))
    return merged


def total_covered(intervals):
    """Total length of the number line covered by at least one interval.

    >>> total_covered([(1, 3), (2, 6)])
    5
    """
    return sum(end - start for start, end in merge_intervals(intervals))


def count_covered_points(intervals, points):
    """How many of the given points lie inside at least one interval (ends included).

    >>> count_covered_points([(1, 3), (5, 8)], [0, 2, 4, 6, 8])
    3
    """
    count = 0
    for p in points:
        for start, end in merge_intervals(intervals):
            if start <= p <= end:
                count += 1
                break
    return count


def find_gaps(intervals, lo, hi):
    """The parts of [lo, hi] not covered by any interval, as (start, end) pairs.

    >>> find_gaps([(2, 4), (6, 7)], 0, 10)
    [(0, 2), (4, 6), (7, 10)]
    """
    gaps = []
    cursor = lo
    for start, end in merge_intervals(intervals):
        if start > cursor:
            gaps.append((cursor, min(start, hi)))
        cursor = max(cursor, end)
        if cursor >= hi:
            break
    if cursor < hi:
        gaps.append((cursor, hi))
    return gaps
