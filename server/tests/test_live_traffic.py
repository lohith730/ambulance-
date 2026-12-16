import urllib.error

from app.live_traffic import GoogleRoutesTraffic, parse_duration
from app.network import build_pilot_network
from app.traffic import TrafficModel

T0 = 1_765_000_000.0


def make(post, max_per_hour=120, interval_s=300):
    net = build_pilot_network()
    tm = TrafficModel(net)
    clock = [T0]
    feed = GoogleRoutesTraffic(net, tm, "test-key", max_per_hour, interval_s, post=post, now=lambda: clock[0])
    return net, tm, feed, clock


def test_parse_duration():
    assert parse_duration("160s") == 160 and parse_duration("3.5s") == 3.5
    assert parse_duration(None) is None and parse_duration("abc") is None


def test_speed_from_routes_answer_and_request_shape():
    calls = []

    def post(url, body, headers):
        calls.append((url, body, headers))
        return {"routes": [{"distanceMeters": 320, "duration": "48s", "staticDuration": "30s"}]}

    net, tm, feed, _ = make(post)
    sid = "J0_0>J0_1"  # 400 m main road
    assert abs(feed.measure(sid) - 320 / 48 * 3.6) < 1e-9
    url, body, headers = calls[0]
    assert url.endswith("/directions/v2:computeRoutes")
    assert body["routingPreference"] == "TRAFFIC_AWARE" and body["travelMode"] == "DRIVE"
    assert headers["X-Goog-FieldMask"] == "routes.duration,routes.staticDuration,routes.distanceMeters"
    assert headers["X-Goog-Api-Key"] == "test-key"


def test_detours_are_ignored():
    net, tm, feed, _ = make(lambda u, b, h: {"routes": [{"distanceMeters": 1500, "duration": "200s"}]})
    assert feed.measure("J0_0>J0_1") is None


def test_budget_and_priority():
    seen = []

    def post(url, body, headers):
        seen.append(body["origin"]["location"]["latLng"]["latitude"])
        return {"routes": [{"distanceMeters": 320, "duration": "60s"}]}

    net, tm, feed, clock = make(post, max_per_hour=120, interval_s=300)  # 10 per round
    priority = ["J3_3>J3_4", "J3_4>J4_4"]  # side roads on an active route
    assert feed.poll(priority, T0) == 10
    assert tm.current_speed("J3_3>J3_4", T0)[1] == "map"     # route roads measured first
    for _ in range(11):
        feed.poll([], T0)
    assert feed.budget_left() == 0 and len(seen) == 120      # never over the hourly budget
    assert feed.poll([], T0) == 0
    clock[0] += 3601
    assert feed.budget_left() == 120


def test_bad_key_stops_the_round():
    n = [0]

    def post(url, body, headers):
        n[0] += 1
        raise urllib.error.HTTPError(url, 403, "PERMISSION_DENIED", {}, None)

    net, tm, feed, _ = make(post)
    assert feed.poll([], T0) == 0
    assert n[0] == 1 and feed.errors == 1


# ------------------------------------------------------------------ TomTom
from app.geo import offset  # noqa: E402
from app.live_traffic import TomTomTraffic, from_env  # noqa: E402
from app.network import ORIGIN  # noqa: E402


def tomtom(answer, max_per_hour=25, interval_s=300):
    net = build_pilot_network()
    tm = TrafficModel(net)
    urls = []

    def get(url):
        urls.append(url)
        return answer(url) if callable(answer) else answer
    feed = TomTomTraffic(net, tm, "tt-key", max_per_hour, interval_s, get=get, now=lambda: T0)
    return net, tm, feed, urls


def flow(points, speed=18, closed=False, confidence=0.9):
    return {"flowSegmentData": {"frc": "FRC3", "currentSpeed": speed, "freeFlowSpeed": 45,
                                "currentTravelTime": 80, "freeFlowTravelTime": 32, "confidence": confidence,
                                "roadClosure": closed,
                                "coordinates": {"coordinate": [{"latitude": a, "longitude": b} for a, b in points]}}}


def along_road(net, sid, reverse=False):
    pts = list(net.segments[sid].points)
    return pts[::-1] if reverse else pts


def test_tomtom_request_and_speed_for_our_direction():
    net = build_pilot_network()
    sid = "J0_0>J0_1"
    _, tm, feed, urls = tomtom(flow(along_road(net, sid), speed=18))
    assert feed.measure_roads(sid) == [(sid, 18.0)]
    u = urls[0]
    assert u.startswith("https://api.tomtom.com/traffic/services/4/flowSegmentData/absolute/18/json?")
    assert "key=tt-key" in u and "unit=kmph" in u and "point=17.43" in u


def test_tomtom_opposite_direction_goes_to_the_reverse_road():
    net = build_pilot_network()
    sid = "J0_0>J0_1"
    _, _, feed, _ = tomtom(flow(along_road(net, sid, reverse=True), speed=9))
    assert feed.measure_roads(sid) == [("J0_1>J0_0", 9.0)]


def test_tomtom_other_road_low_confidence_and_closure():
    net = build_pilot_network()
    sid = "J0_0>J0_1"
    far = [offset(p, 0, 120) for p in along_road(net, sid)]  # a parallel road 120 m away
    assert tomtom(flow(far))[2].measure_roads(sid) == []
    assert tomtom(flow(along_road(net, sid), confidence=0.1))[2].measure_roads(sid) == []
    assert tomtom(flow(along_road(net, sid), closed=True))[2].measure_roads(sid) == [(sid, 2.0)]
    assert tomtom({"flowSegmentData": {}})[2].measure_roads(sid) == []


def test_tomtom_stays_inside_the_free_plan():
    net = build_pilot_network()
    _, tm, feed, urls = tomtom(lambda url: flow([ORIGIN, offset(ORIGIN, 1, 0)]))
    clock = [T0]
    feed.now = lambda: clock[0]
    rounds = 0
    for _ in range(31 * 24 * 12):  # a 31-day month of 5-minute rounds
        feed.poll(["J0_0>J0_1"], clock[0])
        clock[0] += 300
        rounds += 1
    assert len(urls) <= 20_000
    assert len(urls) >= 15_000  # and it does use the allowance


def test_tomtom_bad_key_stops_the_round():
    def get(url):
        raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)
    net, tm, feed, _ = tomtom(None)
    feed.get = get
    assert feed.poll([], T0) == 0
    assert feed.errors == 1 and feed.status()["provider"] == "tomtom"


def test_provider_chosen_from_environment(monkeypatch):
    net = build_pilot_network()
    tm = TrafficModel(net)
    monkeypatch.delenv("GOOGLE_MAPS_API_KEY", raising=False)
    monkeypatch.delenv("TOMTOM_API_KEY", raising=False)
    assert from_env(net, tm) is None
    monkeypatch.setenv("TOMTOM_API_KEY", "x")
    feed = from_env(net, tm)
    assert isinstance(feed, TomTomTraffic) and feed.max_per_hour == 25


def test_simulated_cars_follow_live_speeds():
    from app.system import ManualClock, System
    s = System(clock=ManualClock(T0), seed=1, simulate=True)
    sid = "J0_0>J0_1"
    made_up = s.true_speed(sid, T0)
    s.live = object()  # a live feed is on
    s.traffic.set_map_speed(sid, 7.0, T0)
    assert s.true_speed(sid, T0 + 60) == 7.0
    assert s.true_speed(sid, T0 + 2000) == made_up  # an old reading no longer counts
