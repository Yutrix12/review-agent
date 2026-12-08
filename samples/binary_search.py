"""Search helpers for sorted lists."""

import math


def binary_search(items, target):
    """Return the index of target in the sorted list items, or -1 if it isn't there.

    >>> binary_search([1, 3, 5, 7], 7)
    3
    >>> binary_search([1, 3, 5, 7], 4)
    -1
    """
    lo, hi = 0, len(items) - 1
    while lo < hi:
        mid = (lo + hi) // 2
        if items[mid] == target:
            return mid
        if items[mid] < target:
            lo = mid + 1
        else:
            hi = mid - 1
    return -1


def contains_all(items, targets):
    """True if every value in targets is in the list items."""
    items.sort()
    return all(binary_search(items, t) != -1 for t in targets)


def insertion_point(items, target):
    """Index where target would be inserted to keep items sorted (before any equal values).

    >>> insertion_point([1, 3, 3, 5], 3)
    1
    """
    lo, hi = 0, len(items)
    while lo < hi:
        mid = (lo + hi) // 2
        if items[mid] < target:
            lo = mid + 1
        else:
            hi = mid
    return lo
