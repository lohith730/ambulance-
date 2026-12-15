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
