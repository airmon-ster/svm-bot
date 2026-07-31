"""
hierarchical_astar.py -- two-level (coarse + fine) A* pathfinding over the
navmesh_explorer.py grid ("navmesh/<map>/grid.json"). Pure offline graph
algorithm - no live game connection needed. Feed it a grid.json and two
(x, y, z) points (or node ids directly) and it returns a path.

=== Why hierarchical, not just plain A* (design note) ===
At the navmesh's current scale (a few hundred nodes) plain A* over the fine
grid would already be fast enough on its own - the hierarchical structure
is built anyway because it's the architecture asked for (navmesh +
hierarchical A* + RVO, see memory.md part 17's reset decision), and because
it's the right foundation for where this is headed: multiple maps, denser
meshes, and (eventually) frequent replanning as an RVO layer reacts to a
moving obstacle - a coarse route that only needs recomputing when it's
actually invalidated, refined into fine-grained detail only where needed,
scales far better than re-running full-graph A* from scratch every tick.

=== Two-level design ===
- FINE layer: the navmesh grid itself (nodes = grid cells, edges = proven
  walkable connections from navmesh_explorer.py, weight = 3D Euclidean
  distance between node positions).
- COARSE layer: fine nodes are grouped into clusters by simple spatial
  binning (`cluster_size` fine cells per cluster axis, applied to gx/gy
  only - gz is kept as a separate cluster axis on its own so a cluster
  never spans floors, which would make its "centroid" heuristic meaningless
  across a stairwell gap). A coarse edge connects two clusters if at least
  one fine edge crosses between them; its weight is the shortest such
  crossing edge's weight - an approximation, not a precomputed exact
  intra-cluster shortest path the way textbook HPA* caches "entrances," but
  a reasonable simplification at this scale/stage (see cluster_centroid).

=== Search ===
1. If start and goal fall in the SAME cluster, just run fine A* directly -
   no coarse step needed.
2. Otherwise: run A* on the COARSE graph to get a cluster-level route, then
   stitch a full fine-grained path by running fine A* WITHIN each cluster
   from its entry fine-node to whichever fine node crosses to the next
   cluster in the coarse route (when a cluster pair has more than one
   candidate crossing edge, each is tried and the shortest resulting
   intra-cluster leg wins).

Usage:
    python hierarchical_astar.py --map Station --from -1911 -5678 148 --to 3077 -2778 660
"""
import argparse
import heapq
import json
import math
from collections import defaultdict


def load_grid(path):
    with open(path) as f:
        data = json.load(f)
    # node id -> (x, y, z, gx, gy, gz)
    nodes = {n["id"]: (n["x"], n["y"], n["z"], n["gx"], n["gy"], n["gz"]) for n in data["nodes"]}
    edges = [tuple(e) for e in data["edges"]]
    return nodes, edges


def dist3(pa, pb):
    return math.sqrt((pa[0] - pb[0]) ** 2 + (pa[1] - pb[1]) ** 2 + (pa[2] - pb[2]) ** 2)


def build_adjacency(nodes, edges):
    adj = defaultdict(dict)
    for a, b in edges:
        w = dist3(nodes[a], nodes[b])
        adj[a][b] = w
        adj[b][a] = w
    return adj


def nearest_node(nodes, x, y, z):
    """Straight-line nearest fine node to an arbitrary world point - same
    "nearest node is a guess, not a validated edge" caveat every prior
    strategy in this project has documented (see the archived
    waypoint_graph.py's nearest_node): fine for snapping a live start/goal
    onto the mesh, not a substitute for the mesh's own proven edges."""
    return min(nodes, key=lambda nid: dist3(nodes[nid][:3], (x, y, z)))


def astar(adj, start, goal, heuristic):
    """Generic A* over a {node: {neighbor: weight}} adjacency.
    `heuristic(node, goal) -> float` must be admissible (never overestimate
    true remaining cost) for optimality - pass `lambda a, b: 0.0` for plain
    Dijkstra. Returns a list of nodes [start, ..., goal], or None if
    unreachable."""
    open_set = [(heuristic(start, goal), 0.0, start)]
    came_from = {}
    g_score = {start: 0.0}
    visited = set()
    while open_set:
        _, g, cur = heapq.heappop(open_set)
        if cur in visited:
            continue
        visited.add(cur)
        if cur == goal:
            path = [cur]
            while path[-1] in came_from:
                path.append(came_from[path[-1]])
            path.reverse()
            return path
        for nb, w in adj.get(cur, {}).items():
            ng = g + w
            if ng < g_score.get(nb, float("inf")):
                g_score[nb] = ng
                came_from[nb] = cur
                heapq.heappush(open_set, (ng + heuristic(nb, goal), ng, nb))
    return None


def path_length(path, nodes):
    return sum(dist3(nodes[path[i]][:3], nodes[path[i + 1]][:3]) for i in range(len(path) - 1))


def straight_line_heuristic(nodes):
    return lambda a, b: dist3(nodes[a][:3], nodes[b][:3])


def cluster_key(node, cluster_size):
    _x, _y, _z, gx, gy, gz = node
    return (gx // cluster_size, gy // cluster_size, gz)


def build_coarse_graph(nodes, edges, cluster_of):
    """Returns (coarse_adj, crossing_pairs). `crossing_pairs[(c_a, c_b)]` is
    the list of (fine_a_id, fine_b_id) fine-edge crossings between two
    clusters (stored under both key orderings)."""
    coarse_adj = defaultdict(dict)
    crossing_pairs = defaultdict(list)
    for a, b in edges:
        ca, cb = cluster_of[a], cluster_of[b]
        if ca == cb:
            continue
        w = dist3(nodes[a][:3], nodes[b][:3])
        if cb not in coarse_adj[ca] or w < coarse_adj[ca][cb]:
            coarse_adj[ca][cb] = w
            coarse_adj[cb][ca] = w
        crossing_pairs[(ca, cb)].append((a, b))
        crossing_pairs[(cb, ca)].append((b, a))
    return coarse_adj, crossing_pairs


def cluster_centroid(nodes, member_ids):
    xs = [nodes[n][0] for n in member_ids]
    ys = [nodes[n][1] for n in member_ids]
    zs = [nodes[n][2] for n in member_ids]
    n = len(member_ids)
    return (sum(xs) / n, sum(ys) / n, sum(zs) / n)


def fine_astar_within(adj, nodes, cluster_of, cluster, start, goal):
    """A* restricted to fine nodes inside `cluster` only (start/goal are
    always members by construction of how this is called)."""
    restricted = {n: {nb: w for nb, w in nbrs.items() if cluster_of.get(nb) == cluster}
                  for n, nbrs in adj.items() if cluster_of.get(n) == cluster}
    return astar(restricted, start, goal, straight_line_heuristic(nodes))


def hierarchical_astar(nodes, edges, start_id, goal_id, cluster_size=4, blocked_edges=None):
    """Returns a list of fine node ids [start_id, ..., goal_id], or None if
    genuinely unreachable in the full fine graph. See module docstring for
    the two-level design.

    Falls back to plain full-graph fine A* whenever the hierarchical
    coarse-then-stitch process fails to produce a path, rather than
    reporting "no path" when one may well exist. Found live/offline-tested
    (memory.md part 19): naive spatial-binning clusters (grouping by
    gx//cluster_size, gy//cluster_size, gz) are a GEOMETRIC grouping only -
    they don't guarantee every node inside one cluster is actually mutually
    reachable via intra-cluster edges alone. A real navmesh cluster can have
    a node whose only edges all cross to OTHER clusters (a fine node
    literally on a boundary/corner), which strands it from the rest of its
    own nominal cluster for fine_astar_within()'s restricted search -
    confirmed via a debug trace where cluster (-2,-6,1) had a member node
    (262) with zero reachable intra-cluster path to another member (176),
    even though both nodes are unambiguously connected via the FULL graph
    (just via a route that leaves and re-enters the cluster, which the
    restricted intra-cluster search can't see).

    The textbook HPA* fix is to only ever create "entrances" that are
    verified mutually reachable within a cluster (splitting a cluster into
    connected sub-clusters if needed) - not implemented here; at the
    navmesh's current scale (low hundreds of nodes) a full-graph A* fallback
    costs low-single-digit milliseconds, so correctness-via-fallback is a
    fine trade for now. Revisit with proper connected-sub-cluster splitting
    if/when the mesh grows large enough that the fallback path stops being
    cheap.
    """
    if start_id not in nodes or goal_id not in nodes:
        return None
    if blocked_edges:
        # A navmesh edge only proves connectivity was found (possibly via a wiggled
        # approach angle during exploration, see navmesh_explorer.py's ANGLE_WIGGLES_DEG),
        # NOT that a straight-line chord between the two points is walkable - found live
        # (memory.md part 21): roam.py's straight-line steering walked into the same wall
        # a wiggled probe originally routed around. Callers (roam.py) blacklist an edge
        # after a live hop fails and replan around it here - same fix the archived
        # path_follower.py's drive_graph_to_goal used for the identical class of problem
        # (memory.md part 14).
        edges = [e for e in edges if frozenset(e) not in blocked_edges]
    adj = build_adjacency(nodes, edges)

    def full_fallback():
        return astar(adj, start_id, goal_id, straight_line_heuristic(nodes))

    cluster_of = {nid: cluster_key(n, cluster_size) for nid, n in nodes.items()}
    start_cluster = cluster_of[start_id]
    goal_cluster = cluster_of[goal_id]

    if start_cluster == goal_cluster:
        return astar(adj, start_id, goal_id, straight_line_heuristic(nodes))

    coarse_adj, crossing_pairs = build_coarse_graph(nodes, edges, cluster_of)
    members = defaultdict(list)
    for nid, c in cluster_of.items():
        members[c].append(nid)
    centroids = {c: cluster_centroid(nodes, ids) for c, ids in members.items()}

    if start_cluster not in coarse_adj:
        return full_fallback()  # isolated single-cluster component, no crossing edges at all

    coarse_heuristic = lambda a, b: dist3(centroids[a], centroids[b])
    coarse_path = astar(coarse_adj, start_cluster, goal_cluster, coarse_heuristic)
    if coarse_path is None:
        return full_fallback()

    full_path = [start_id]
    cur_entry = start_id
    for i in range(len(coarse_path) - 1):
        c_a, c_b = coarse_path[i], coarse_path[i + 1]
        best_leg, best_next_entry, best_len = None, None, float("inf")
        for fa, fb in crossing_pairs[(c_a, c_b)]:
            leg = fine_astar_within(adj, nodes, cluster_of, c_a, cur_entry, fa)
            if leg is None:
                continue
            total = path_length(leg, nodes) + dist3(nodes[fa][:3], nodes[fb][:3])
            if total < best_len:
                best_len, best_leg, best_next_entry = total, leg, fb
        if best_leg is None:
            return full_fallback()  # coarse graph implied a route but no intra-cluster leg worked
        full_path.extend(best_leg[1:])
        full_path.append(best_next_entry)
        cur_entry = best_next_entry

    final_leg = fine_astar_within(adj, nodes, cluster_of, goal_cluster, cur_entry, goal_id)
    if final_leg is None:
        return full_fallback()
    full_path.extend(final_leg[1:])
    return full_path


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--map", required=True)
    ap.add_argument("--from", dest="from_xyz", type=float, nargs=3, required=True, metavar=("X", "Y", "Z"))
    ap.add_argument("--to", dest="to_xyz", type=float, nargs=3, required=True, metavar=("X", "Y", "Z"))
    ap.add_argument("--cluster-size", type=int, default=4,
                     help="Fine cells per coarse cluster axis (default 4).")
    args = ap.parse_args()

    import os
    grid_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "navmesh", args.map, "grid.json")
    nodes, edges = load_grid(grid_path)
    print(f"Loaded {len(nodes)} nodes, {len(edges)} edges from {grid_path}")

    start_id = nearest_node(nodes, *args.from_xyz)
    goal_id = nearest_node(nodes, *args.to_xyz)
    print(f"Start snapped to node {start_id} @ {nodes[start_id][:3]}")
    print(f"Goal snapped to node {goal_id} @ {nodes[goal_id][:3]}")

    path = hierarchical_astar(nodes, edges, start_id, goal_id, cluster_size=args.cluster_size)
    if path is None:
        print("No path found.")
        return
    print(f"Path: {len(path)} fine nodes, {path_length(path, nodes):.0f} units")
    for nid in path:
        x, y, z, gx, gy, gz = nodes[nid]
        print(f"  id={nid} ({x:.0f},{y:.0f},{z:.0f}) grid=({gx},{gy},{gz})")


if __name__ == "__main__":
    main()
