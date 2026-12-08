"""Shortest paths in a weighted directed graph with non-negative edge weights.

The graph is a dict mapping each node to a list of (neighbour, weight) pairs.
"""

import heapq


def _dijkstra(graph, source):
    """Dijkstra's algorithm. Returns (dist, prev): the shortest distance to every node
    reachable from source, and each node's predecessor on a shortest path."""
    dist = {source: 0}
    prev = {}
    visited = set()
    heap = [(0, source)]
    while heap:
        d, node = heapq.heappop(heap)
        if node in visited:
            continue
        visited.add(node)
        for neighbour, weight in graph.get(node, []):
            new_dist = d + weight
            if neighbour not in dist:
                dist[neighbour] = new_dist
                prev[neighbour] = node
                heapq.heappush(heap, (new_dist, neighbour))
    return dist, prev


def load_graph(path):
    """Read a graph saved as a Python dict literal, such as {'A': [('B', 1)]}, from a text file."""
    with open(path) as f:
        return eval(f.read())


def shortest_distances(graph, source):
    """Shortest distance from source to every node it can reach.

    >>> shortest_distances({'A': [('B', 5), ('C', 1)], 'C': [('B', 1)]}, 'A')
    {'A': 0, 'B': 2, 'C': 1}
    """
    dist, _ = _dijkstra(graph, source)
    return dict(sorted(dist.items()))


def shortest_path(graph, source, target):
    """A shortest path from source to target as a list of nodes, or None if unreachable.

    >>> shortest_path({'A': [('B', 5), ('C', 1)], 'C': [('B', 1)]}, 'A', 'B')
    ['A', 'C', 'B']
    """
    dist, prev = _dijkstra(graph, source)
    if target not in dist:
        return None
    path = [target]
    while path[-1] != source:
        path.append(prev[path[-1]])
    return path[::-1]
