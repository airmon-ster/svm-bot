"""
waypoint_graph.py -- build an empirical navigation graph from one or more
recorded trajectory CSVs (record_trajectory.py output), and answer
shortest-path queries between any two points on the graph.

Why this exists (2026-07-30, replacing path_follower.py's pure_pursuit as
the "follow the recorded route" strategy): the raw CSV is a single
CHRONOLOGICAL walk, not a route. A free-roam recording in a small room
revisits the same physical spots constantly - measured against the
Station session: 94% of points have a non-adjacent revisit within 100
units, up to 13 separate passes through the same spot. goto_pure_pursuit's
nearest-point-on-polyline projection assumes the path never crosses
itself; against data like this it doesn't degrade gracefully, it locks
onto whichever loop/crossing is most locally convenient at each tick and
never advances - live-observed as the merc staying stuck circling one
room instead of covering the walked area (user report, 2026-07-30,
tested right after the goto_continuous stick-jitter fix, which itself
worked fine - this is a routing problem, not a control problem).

Fix: treat the recording as raw material for a GRAPH, not a fixed route.
- Cluster nearby samples into NODES (dedupes revisits - every pass through
  the same doorway collapses into one node).
- Keep an EDGE for every consecutive-sample transition between two
  DIFFERENT nodes, and only that - never a nearest-neighbor guess between
  spatially-close-but-unconnected points (same principle already stated
  in record_trajectory.py's docstring/memory.md: two points can be close
  in space but only reachable via a long way around, e.g. opposite sides
  of a wall - a nearest-neighbor edge would silently claim a straight
  line through the wall is walkable).
- Real shortest-path search (Dijkstra) between any two live positions then
  always returns an ACTUALLY-WALKED route with no self-intersection
  ambiguity, because the graph has already deduplicated revisits into
  single nodes.

Multiple recordings (add_trajectory called more than once, e.g. several
sessions on the same map) merge into one graph automatically - overlapping
areas share nodes (within cluster_radius), extending the reachable area
without needing to re-walk everything in one take.
"""
import argparse
import heapq
import math
from collections import defaultdict

from path_follower import load_csv_trajectory


class WaypointGraph:
    def __init__(self, cluster_radius=100.0):
        self.cluster_radius = cluster_radius
        self.nodes = []  # list of [x, y, sample_count] - position is a running average
        self.edges = defaultdict(dict)  # node_idx -> {neighbor_idx: weight}
        self.edge_input = {}  # (from_idx, to_idx) ORDERED -> {"start_yaw": deg, "trace": [(dt, lx, ly,
                               # rx, ry), ...]} - directional, see add_trajectory_with_input for why
                               # this can't be frozenset-keyed, and why start_yaw is needed at all

    def _find_or_create_node(self, x, y):
        best_i, best_d = None, self.cluster_radius
        for i, (nx, ny, _n) in enumerate(self.nodes):
            d = math.hypot(x - nx, y - ny)
            if d <= best_d:
                best_i, best_d = i, d
        if best_i is not None:
            return best_i
        self.nodes.append([x, y, 0])
        return len(self.nodes) - 1

    def _accumulate(self, idx, x, y):
        nx, ny, n = self.nodes[idx]
        n2 = n + 1
        self.nodes[idx] = [(nx * n + x) / n2, (ny * n + y) / n2, n2]

    def add_trajectory(self, points):
        """points: list of (x, y[, ...]) in recorded chronological order.
        Adds/extends nodes and adds an edge for every consecutive-sample
        transition between two different nodes - see module docstring for
        why consecutive-only, never nearest-neighbor."""
        prev_idx = None
        for p in points:
            x, y = p[0], p[1]
            idx = self._find_or_create_node(x, y)
            self._accumulate(idx, x, y)
            if prev_idx is not None and prev_idx != idx:
                d = math.hypot(self.nodes[prev_idx][0] - self.nodes[idx][0],
                                self.nodes[prev_idx][1] - self.nodes[idx][1])
                if idx not in self.edges[prev_idx] or d < self.edges[prev_idx][idx]:
                    self.edges[prev_idx][idx] = d
                    self.edges[idx][prev_idx] = d
            prev_idx = idx

    def add_trajectory_with_input(self, rows):
        """Like add_trajectory, but `rows` are path_follower.load_recorded_input()-
        style dicts (keys t/x/y/lx/ly/rx/ry) - builds nodes/edges exactly the same
        way, AND captures, per edge, the actual recorded stick samples that
        produced that specific transition: self.edge_input[frozenset({a,b})] = a
        list of (dt, lx, ly, rx, ry) tuples, dt rebased so the first sample is
        0.0. Added 2026-07-31 (memory.md part 16) so a graph-based replanning
        driver can replay the human's exact recorded movement+aim for a hop
        instead of deriving steering from a position-based control law (see
        path_follower.goto_edge_replay / drive_graph_to_goal_replay) - this is
        what reproduces point of aim while keeping the graph's replanning/
        rerouting robustness ("restart from anywhere", edge blacklisting).

        `self.edge_input` is keyed by an ORDERED (from_idx, to_idx) tuple, NOT
        a frozenset like `self.edges` - a recorded stick trace is inherently
        directional (walking A->B is a different recorded input than walking
        B->A, not just the same trace played backward), unlike `self.edges`'
        weight, which is a legitimately undirected distance. A live run found
        this the hard way (memory.md part 16): the first version of this
        method stored traces under `frozenset((prev_idx, idx))`, and
        drive_graph_to_goal_replay looked them up the same way regardless of
        which direction the replanned route actually needed - so a hop that
        needed to traverse a recorded edge in REVERSE played the forward
        trace anyway, driving the merc roughly the wrong way. Every edge
        lookup must now match the exact recorded direction; the reverse
        direction (if never recorded that way) has no trace and the caller
        falls back to a position-based control law instead of guessing at a
        reversal.

        Each entry also carries `start_yaw` (the recorded yaw_deg at the
        edge's first sample) - a SECOND live bug found the same session: even
        with direction fixed, replay progress was wildly inconsistent
        (sometimes real progress, sometimes moving further from the target)
        because the left stick's forward/strafe is relative to CURRENT
        facing, not an absolute world direction - replaying the exact
        recorded deflections only reproduces the same world-space movement
        if playback starts at roughly the recording's original yaw at that
        moment. A replanned hop can start from any live yaw (leftover from
        whatever the merc was doing before this hop), so goto_edge_replay
        must turn_to(start_yaw) FIRST before playing the trace - see its
        docstring.

        The "pending" window accumulates every sample since the last node
        change (not just a fixed lookback), so a long wandering stretch inside
        one node's cluster before finally departing to another node is
        captured in full, not truncated - the tradeoff is that a very long
        loiter immediately before a transition produces a long edge trace: not
        tuned/optimized this session, just the straightforward faithful
        capture.

        If the same DIRECTED edge occurs more than once (revisited the same
        way, or multiple merged recordings), the trace is kept for whichever
        occurrence produced the SHORTEST node-to-node distance - the same
        tie-break add_trajectory() already uses for edge weight, not
        necessarily "the best" replay, just a deterministic, consistent
        choice."""
        prev_idx = None
        pending = []
        for row in rows:
            x, y = row["x"], row["y"]
            idx = self._find_or_create_node(x, y)
            self._accumulate(idx, x, y)
            pending.append(row)
            if prev_idx is not None and prev_idx != idx:
                d = math.hypot(self.nodes[prev_idx][0] - self.nodes[idx][0],
                                self.nodes[prev_idx][1] - self.nodes[idx][1])
                is_new_shortest = idx not in self.edges[prev_idx] or d < self.edges[prev_idx][idx]
                if is_new_shortest:
                    self.edges[prev_idx][idx] = d
                    self.edges[idx][prev_idx] = d
                directed_key = (prev_idx, idx)
                if directed_key not in self.edge_input or is_new_shortest:
                    t0 = pending[0]["t"]
                    self.edge_input[directed_key] = {
                        "start_yaw": pending[0]["yaw"],
                        "trace": [(r["t"] - t0, r["lx"], r["ly"], r["rx"], r["ry"]) for r in pending],
                    }
                pending = [row]
            prev_idx = idx

    def nearest_node(self, x, y):
        return min(range(len(self.nodes)), key=lambda i: math.hypot(self.nodes[i][0] - x, self.nodes[i][1] - y))

    def shortest_path_indices(self, start_xy, goal_xy, blocked_edges=None):
        """Like shortest_path, but returns node INDICES (not positions) -
        lets a caller identify exactly which edge was used for each hop, to
        blacklist a specific edge after a live failure (see
        path_follower.drive_graph_to_goal). `blocked_edges`: optional set
        of frozenset({a, b}) pairs to route around - added 2026-07-30 after
        a live run ground on ONE edge for 138 failed jump-recovery attempts
        (17+ minutes): the graph only validates that a human walked
        SOME (possibly curved) path between two node centers, not that the
        straight-line chord between them is clear - driving always aims
        straight at the target, so a curved real edge can produce an
        un-drivable straight chord. Dijkstra has no way to know an edge is
        bad until it's actually tried live, so the caller discovers this
        and feeds it back here to route around it on the next replan."""
        blocked_edges = blocked_edges or set()
        s = self.nearest_node(*start_xy)
        g = self.nearest_node(*goal_xy)
        dist = {s: 0.0}
        prev = {}
        pq = [(0.0, s)]
        visited = set()
        while pq:
            d, u = heapq.heappop(pq)
            if u in visited:
                continue
            visited.add(u)
            if u == g:
                break
            for v, w in self.edges[u].items():
                if frozenset((u, v)) in blocked_edges:
                    continue
                nd = d + w
                if nd < dist.get(v, float("inf")):
                    dist[v] = nd
                    prev[v] = u
                    heapq.heappush(pq, (nd, v))
        if g not in dist:
            return None
        path = [g]
        while path[-1] != s:
            path.append(prev[path[-1]])
        path.reverse()
        return path

    def shortest_path(self, start_xy, goal_xy):
        """Dijkstra from the node nearest start_xy to the node nearest
        goal_xy. Returns a list of (x, y) node positions (start to goal
        inclusive), or None if the graph is disconnected between them."""
        indices = self.shortest_path_indices(start_xy, goal_xy)
        if indices is None:
            return None
        return [(self.nodes[i][0], self.nodes[i][1]) for i in indices]


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--csv", nargs="+", default=["maps/Station/session_20260730T194238Z.csv"])
    ap.add_argument("--cluster-radius", type=float, default=100.0)
    ap.add_argument("--from", dest="from_xy", type=float, nargs=2, metavar=("X", "Y"))
    ap.add_argument("--to", dest="to_xy", type=float, nargs=2, metavar=("X", "Y"))
    args = ap.parse_args()

    graph = WaypointGraph(cluster_radius=args.cluster_radius)
    total_pts = 0
    for csv_path in args.csv:
        pts = load_csv_trajectory(csv_path)
        graph.add_trajectory(pts)
        total_pts += len(pts)

    n_edges = sum(len(v) for v in graph.edges.values()) // 2
    print(f"{total_pts} raw points -> {len(graph.nodes)} nodes, {n_edges} edges "
          f"(cluster_radius={args.cluster_radius})")

    if args.from_xy and args.to_xy:
        path = graph.shortest_path(tuple(args.from_xy), tuple(args.to_xy))
        if path is None:
            print("No path found (disconnected graph).")
        else:
            length = sum(math.hypot(path[i + 1][0] - path[i][0], path[i + 1][1] - path[i][1])
                         for i in range(len(path) - 1))
            print(f"Path: {len(path)} nodes, {length:.0f} units")
            for x, y in path:
                print(f"  ({x:.0f},{y:.0f})")
