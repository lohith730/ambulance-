import 'dart:async';

import 'package:material_ui/material_ui.dart';

import '../api.dart';
import '../app.dart';
import '../city_map.dart';
import '../location.dart';

/// Driver app: sends speed in, speaks an alert out. It never shows where ambulances are.
class DriverScreen extends StatefulWidget {
  const DriverScreen({super.key});
  @override
  State<DriverScreen> createState() => _DriverScreenState();
}

class _DriverScreenState extends State<DriverScreen> {
  bool running = false, useGps = true;
  Fix? fix;
  double demoHeading = 90, demoSpeed = 20;
  StreamSubscription<Fix>? gpsSub;
  Timer? sender;
  LiveChannel? ch;
  String? alert, problem;
  Timer? _clearAlert;
  final _spoken = <int>{};

  @override
  void dispose() {
    _cancel(); // no setState here: the screen is going away
    super.dispose();
  }

  Future<void> _start() async {
    final s = AppScope.of(context);
    if (useGps) {
      final p = await Gps.problem();
      if (p != null) {
        setState(() => problem = p);
        return;
      }
      gpsSub = Gps.stream().listen((f) {
        fix = f;
        s.netFor((f.lat, f.lng)).catchError((_) {});  // the roads where the car is, anywhere in India
      });
    } else if (fix == null) {
      setState(() => problem = 'Tap the map to put your car on a road.');
      return;
    }
    ch = s.api.live('/ws/driver/${s.session!.scope}', (m) {
      if (m['type'] == 'alert') _alert(m['alert_id'] as int);
    });
    sender = Timer.periodic(const Duration(seconds: 2), (_) => _send());
    setState(() {
      running = true;
      problem = null;
    });
    _send();
  }

  void _cancel() {
    gpsSub?.cancel();
    sender?.cancel();
    ch?.close();
    gpsSub = null;
    sender = null;
    ch = null;
  }

  void _stop() {
    _cancel();
    if (mounted) setState(() => running = false);
  }

  Future<void> _send() async {
    final f = fix;
    if (f == null) return;
    final s = AppScope.of(context);
    final heading = useGps ? f.heading : demoHeading;
    final speed = useGps ? f.speedKmph : demoSpeed;
    try {
      final r = await s.api.post('/api/drivers/${s.session!.scope}/location',
          {'lat': f.lat, 'lng': f.lng, 'heading': heading, 'speed_kmph': speed}) as Map<String, dynamic>;
      for (final a in (r['alerts'] as List? ?? const [])) {
        _alert(a['alert_id'] as int);
      }
      if (problem != null && mounted) setState(() => problem = null);
    } on ApiException catch (e) {
      if (mounted) setState(() => problem = e.message);
    } catch (_) {
      if (mounted) setState(() => problem = s.t('offline'));
    }
  }

  void _alert(int id) {
    if (!mounted || !_spoken.add(id)) return; // the same alert can come by socket and by reply
    final s = AppScope.of(context);
    final msg = s.t('driverAlert');
    s.api.post('/api/alerts/$id/ack').catchError((_) => null);
    s.voice.say(msg, s.lang); // voice, so nobody needs to touch the phone
    setState(() => alert = msg);
    _clearAlert?.cancel();
    _clearAlert = Timer(const Duration(seconds: 15), () => mounted ? setState(() => alert = null) : null);
  }

  @override
  Widget build(BuildContext context) {
    final s = AppScope.of(context);
    return ListView(padding: const EdgeInsets.all(16), children: [
      if (alert != null)
        Container(
          key: const Key('alert'),
          padding: const EdgeInsets.all(18),
          margin: const EdgeInsets.only(bottom: 12),
          decoration: BoxDecoration(color: const Color(0xFFFFF5F5), border: Border.all(color: Colors.red, width: 3), borderRadius: BorderRadius.circular(12)),
          child: Text('🚑 $alert', style: const TextStyle(fontSize: 22, fontWeight: FontWeight.bold)),
        ),
      Text(s.t('driverIdle')),
      const SizedBox(height: 12),
      Row(children: [
        FilledButton(
          key: const Key('drive'),
          style: FilledButton.styleFrom(backgroundColor: running ? Colors.grey : Colors.green, padding: const EdgeInsets.symmetric(horizontal: 32, vertical: 16)),
          onPressed: running ? _stop : _start,
          child: Text(running ? s.t('stop') : s.t('start'), style: const TextStyle(fontSize: 20)),
        ),
        const SizedBox(width: 12),
        Expanded(child: Text(running ? s.t('driving') : s.t('paused'))),
      ]),
      if (problem != null) Padding(padding: const EdgeInsets.only(top: 8), child: Text(problem!, style: const TextStyle(color: Colors.red))),
      SwitchListTile(
        contentPadding: EdgeInsets.zero,
        title: const Text('Use this phone\'s GPS'),
        subtitle: const Text('Turn off to test: tap the map to place the car and pick a direction'),
        value: useGps,
        onChanged: running ? null : (v) => setState(() => useGps = v),
      ),
      if (!useGps) ...[
        Row(children: [
          const Text('Heading '),
          DropdownButton<double>(
            value: demoHeading,
            items: const [
              DropdownMenuItem(value: 0, child: Text('North ↑')),
              DropdownMenuItem(value: 90, child: Text('East →')),
              DropdownMenuItem(value: 180, child: Text('South ↓')),
              DropdownMenuItem(value: 270, child: Text('West ←')),
            ],
            onChanged: (v) => setState(() => demoHeading = v ?? 90),
          ),
          const SizedBox(width: 16),
          Text('${demoSpeed.round()} km/h'),
          Expanded(child: Slider(value: demoSpeed, min: 0, max: 60, onChanged: (v) => setState(() => demoSpeed = v))),
        ]),
        if (s.net != null)
          Card(
            clipBehavior: Clip.antiAlias,
            child: CityMap(
              net: s.net!,
              markers: [if (fix != null) MapMarker(MarkerKind.me, (fix!.lat, fix!.lng), 'You')],
              onTap: (p) => setState(() => fix = Fix(p.$1, p.$2)),
            ),
          ),
      ],
    ]);
  }
}
