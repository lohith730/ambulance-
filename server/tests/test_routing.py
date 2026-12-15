"""A* must give the same fastest route as Dijkstra, while looking at fewer junctions."""
import random

from app.geo import offset
from app.network import ORIGIN, Junction, RoadNetwork, build_pilot_network
from app.routing import MAX_SPEED_FACTOR, Router
from app.traffic import TrafficModel

T0 = 1_765_000_000.0


def big_grid(n: int = 30, spacing: float = 250.0) -> RoadNetwork:
    """n x n city with slightly bent streets, faster main roads every 5th row and column."""
    rnd = random.Random(7)
    net = RoadNetwork(name="test grid")
    for r in range(n):
        for c in range(n):
            p = offset(ORIGIN, c * spacing + rnd.uniform(-30, 30), r * spacing + rnd.uniform(-30, 30))
            net.add_junction(Junction(f"{r}_{c}", p))
    for r in range(n):
        for c in range(n):
            for dr, dc in ((0, 1), (1, 0)):
                rr, cc = r + dr, c + dc
                if rr < n and cc < n:
                    main = (r % 5 == 0 and dr == 0) or (c % 5 == 0 and dc == 0)
                    net.add_road(f"{r}_{c}", f"{rr}_{cc}", 50 if main else 30, main=main)
    return net


def random_traffic(net: RoadNetwork, seed: int) -> TrafficModel:
    """Jams, blocked roads, and some roads reported faster than the router will plan with."""
    rnd = random.Random(seed)
    tm = TrafficModel(net)
    for sid, seg in net.segments.items():
        x = rnd.random()
        if x < 0.03:
            tm.block(sid)
        elif x < 0.6:
            tm.set_map_speed(sid, seg.free_flow_kmph * rnd.uniform(0.05, 2.5), T0)
    return tm


def test_astar_matches_dijkstra_on_random_traffic():
    net = build_pilot_network()
    js = list(net.junctions)
    for seed in range(20):
        tm = random_traffic(net, seed)
        r = Router(net, tm, ambulance_factor=random.Random(seed).uniform(0.7, 1.0))
        rnd = random.Random(100 + seed)
        for _ in range(15):
            a, b = rnd.sample(js, 2)
            offset_s = rnd.choice([0.0, 90.0])
            fast = r.fastest(a, b, T0, offset_s)
            slow = r.fastest(a, b, T0, offset_s, astar=False)
            assert (fast is None) == (slow is None)
            if fast:
                assert abs(fast.total_s - slow.total_s) < 1e-6
                assert fast.junctions[0] == a and fast.junctions[-1] == b


def test_estimate_never_overstates_time_left():
    """The heuristic is a lower bound on the real best time from every junction."""
    net = build_pilot_network()
    tm = random_traffic(net, 3)
    r = Router(net, tm)
    dst = "J5_5"
    for j in net.junctions:
        if j == dst:
            continue
        route = r.fastest(j, dst, T0, astar=False)
        if route:
            assert r.time_left_estimate(j, dst) <= route.total_s


def test_astar_looks_at_far_fewer_junctions():
    net = big_grid()
    tm = TrafficModel(net)
    r = Router(net, tm)
    # Typical trips: an ambulance a few km from the patient. (Corner to corner across a perfect
    # grid is A*'s worst case, as every path is about as long; it still finds the same route.)
    pairs = [("2_2", "8_9"), ("15_15", "18_12"), ("10_25", "4_20"), ("20_5", "12_10")]
    a_total = d_total = 0
    for a, b in pairs:
        fast = r.fastest(a, b, T0)
        a_total += r.last_expanded
        slow = r.fastest(a, b, T0, astar=False)
        d_total += r.last_expanded
        assert abs(fast.total_s - slow.total_s) < 1e-6
    assert a_total < 0.5 * d_total


def test_reported_speeds_above_the_cap_are_not_planned():
    net = build_pilot_network()
    tm = TrafficModel(net)
    sid = "J0_0>J0_1"
    seg = net.segments[sid]
    tm.set_map_speed(sid, seg.free_flow_kmph * 10, T0)
    t = Router(net, tm).seg_time(sid, T0, 0)
    assert abs(t - seg.length_m / (seg.free_flow_kmph * MAX_SPEED_FACTOR / 3.6)) < 1e-6


def test_alternatives_still_work_with_astar():
    net = big_grid(12)
    r = Router(net, TrafficModel(net))
    routes = r.alternatives("1_1", "9_8", T0, k=4)
    assert len(routes) >= 2
    assert len({tuple(x.segments) for x in routes}) == len(routes)
