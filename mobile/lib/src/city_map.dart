import 'dart:math' as math;

import 'package:material_ui/material_ui.dart';

typedef LatLng = (double, double);

LatLng latLngOf(dynamic p) => ((p[0] as num).toDouble(), (p[1] as num).toDouble());

class RoadNet {
  RoadNet(this.roads, this.main, this.name);
  final List<List<LatLng>> roads;
  final List<bool> main;
  final String name;

  factory RoadNet.fromJson(Map<String, dynamic> j) {
    final roads = <List<LatLng>>[], main = <bool>[];
    for (final s in j['segments'] as List) {
      final pts = (s['points'] as List?) ?? const [];
      if (pts.length < 2) continue;
      roads.add([for (final p in pts) latLngOf(p)]);
      main.add(s['main'] == true || ((s['free_flow'] as num?) ?? 0) >= 50);
    }
    return RoadNet(roads, main, (j['name'] as String?) ?? '');
  }
}

/// Lat/lng to screen and back, same scale both ways so streets keep their shape.
class Projection {
  Projection(RoadNet net, this.size, {this.pad = 16}) {
    var minLat = 90.0, maxLat = -90.0, minLng = 180.0, maxLng = -180.0;
    for (final r in net.roads) {
      for (final (lat, lng) in r) {
        minLat = math.min(minLat, lat);
        maxLat = math.max(maxLat, lat);
        minLng = math.min(minLng, lng);
        maxLng = math.max(maxLng, lng);
      }
    }
    if (minLat > maxLat) (minLat, maxLat, minLng, maxLng) = (0.0, 1.0, 0.0, 1.0);
    _minLng = minLng;
    _maxLat = maxLat;
    _kx = math.cos((minLat + maxLat) / 2 * math.pi / 180);
    final spanX = math.max((maxLng - minLng) * _kx, 1e-9), spanY = math.max(maxLat - minLat, 1e-9);
    _scale = math.min((size.width - 2 * pad) / spanX, (size.height - 2 * pad) / spanY);
    _ox = (size.width - spanX * _scale) / 2;
    _oy = (size.height - spanY * _scale) / 2;
  }
  final Size size;
  final double pad;
  late final double _minLng, _maxLat, _kx, _scale, _ox, _oy;

  Offset toScreen(LatLng p) => Offset(_ox + (p.$2 - _minLng) * _kx * _scale, _oy + (_maxLat - p.$1) * _scale);
  LatLng toLatLng(Offset o) => (_maxLat - (o.dy - _oy) / _scale, _minLng + (o.dx - _ox) / (_kx * _scale));
}

enum MarkerKind { ambulance, patient, hospital, me }

class MapMarker {
  const MapMarker(this.kind, this.pos, [this.label = '']);
  final MarkerKind kind;
  final LatLng pos;
  final String label;
}

class CityMap extends StatelessWidget {
  const CityMap({super.key, required this.net, this.markers = const [], this.route = const [], this.onTap, this.height = 320});
  final RoadNet net;
  final List<MapMarker> markers;
  final List<LatLng> route;
  final void Function(LatLng)? onTap;
  final double height;

  @override
  Widget build(BuildContext context) {
    return SizedBox(
      height: height,
      child: LayoutBuilder(builder: (context, c) {
        final proj = Projection(net, Size(c.maxWidth, c.maxHeight));
        return GestureDetector(
          onTapUp: onTap == null ? null : (d) => onTap!(proj.toLatLng(d.localPosition)),
          child: Stack(children: [
            Positioned.fill(child: RepaintBoundary(child: CustomPaint(painter: _RoadsPainter(net, proj)))),
            Positioned.fill(child: CustomPaint(painter: _OverlayPainter(proj, markers, route))),
            if (net.name.isNotEmpty && net.name != 'Simulated grid')
              const Positioned(right: 4, bottom: 2,
                  child: Text('© OpenStreetMap contributors', style: TextStyle(fontSize: 10, color: Colors.black45))),
          ]),
        );
      }),
    );
  }
}

class _RoadsPainter extends CustomPainter {
  _RoadsPainter(this.net, this.proj);
  final RoadNet net;
  final Projection proj;

  @override
  void paint(Canvas canvas, Size size) {
    final dense = net.roads.length > 400;
    final minor = Paint()
      ..color = const Color(0xFFCED4DA)
      ..style = PaintingStyle.stroke
      ..strokeCap = StrokeCap.round
      ..strokeWidth = dense ? 1.2 : 3;
    final major = Paint()
      ..color = const Color(0xFFADB5BD)
      ..style = PaintingStyle.stroke
      ..strokeCap = StrokeCap.round
      ..strokeWidth = dense ? 2.2 : 4.5;
    for (var i = 0; i < net.roads.length; i++) {
      final r = net.roads[i];
      final path = Path()..moveTo(proj.toScreen(r.first).dx, proj.toScreen(r.first).dy);
      for (final p in r.skip(1)) {
        final o = proj.toScreen(p);
        path.lineTo(o.dx, o.dy);
      }
      canvas.drawPath(path, net.main[i] ? major : minor);
    }
  }

  @override
  bool shouldRepaint(_RoadsPainter old) => old.net != net || old.proj.size != proj.size;
}

class _OverlayPainter extends CustomPainter {
  _OverlayPainter(this.proj, this.markers, this.route);
  final Projection proj;
  final List<MapMarker> markers;
  final List<LatLng> route;

  @override
  void paint(Canvas canvas, Size size) {
    if (route.length >= 2) {
      final path = Path();
      for (var i = 0; i < route.length; i++) {
        final o = proj.toScreen(route[i]);
        i == 0 ? path.moveTo(o.dx, o.dy) : path.lineTo(o.dx, o.dy);
      }
      canvas.drawPath(
          path,
          Paint()
            ..color = const Color(0x881971C2)
            ..style = PaintingStyle.stroke
            ..strokeWidth = 7
            ..strokeJoin = StrokeJoin.round
            ..strokeCap = StrokeCap.round);
    }
    for (final m in markers) {
      final o = proj.toScreen(m.pos);
      switch (m.kind) {
        case MarkerKind.patient:
          canvas.drawCircle(o, 12, Paint()..color = const Color(0x44E03131));
          canvas.drawCircle(o, 6, Paint()..color = const Color(0xFFE03131));
        case MarkerKind.hospital:
          _square(canvas, o, const Color(0xFF1971C2), Colors.white);
        case MarkerKind.ambulance:
          _square(canvas, o, Colors.white, const Color(0xFFE03131), border: const Color(0xFFE03131));
        case MarkerKind.me:
          canvas.drawCircle(o, 9, Paint()..color = Colors.white);
          canvas.drawCircle(o, 7, Paint()..color = const Color(0xFF7048E8));
      }
      if (m.label.isNotEmpty) {
        final tp = TextPainter(
            text: TextSpan(text: m.label, style: const TextStyle(fontSize: 11, fontWeight: FontWeight.w600, color: Colors.black87)),
            textDirection: TextDirection.ltr)
          ..layout();
        tp.paint(canvas, o + Offset(-tp.width / 2, -26));
      }
    }
  }

  void _square(Canvas c, Offset o, Color fill, Color cross, {Color? border}) {
    final r = RRect.fromRectAndRadius(Rect.fromCenter(center: o, width: 22, height: 22), const Radius.circular(5));
    c.drawRRect(r, Paint()..color = fill);
    if (border != null) {
      c.drawRRect(r, Paint()
        ..color = border
        ..style = PaintingStyle.stroke
        ..strokeWidth = 2);
    }
    final p = Paint()..color = cross;
    c.drawRect(Rect.fromCenter(center: o, width: 4, height: 13), p);
    c.drawRect(Rect.fromCenter(center: o, width: 13, height: 4), p);
  }

  @override
  bool shouldRepaint(_OverlayPainter old) => true;
}
