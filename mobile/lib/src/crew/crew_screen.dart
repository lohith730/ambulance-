import 'dart:async';

import 'package:material_ui/material_ui.dart';

import '../api.dart';
import '../app.dart';
import '../city_map.dart';
import '../location.dart';

/// The ambulance phone: route with spoken changes, patient details, vitals and trip status.
class CrewScreen extends StatefulWidget {
  const CrewScreen({super.key});
  @override
  State<CrewScreen> createState() => _CrewScreenState();
}

class _CrewScreenState extends State<CrewScreen> {
  List<Map<String, dynamic>> ambulances = [];
  Map<String, dynamic>? trip;
  LiveChannel? ch;
  Timer? poll;
  StreamSubscription<Fix>? gpsSub;
  bool shareGps = false;
  String? gpsError, voiceMsg, error;
  DateTime _lastSent = DateTime.fromMillisecondsSinceEpoch(0);

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) => _start());
  }

  Future<void> _start() async {
    final s = AppScope.of(context);
    try {
      final list = (await s.api.get('/api/ambulances') as List).cast<Map<String, dynamic>>();
      setState(() => ambulances = list);
      // The ambulance may be in a place loaded on demand, anywhere in India: show its roads.
      final me = list.where((a) => a['id'] == s.session?.scope).firstOrNull;
      if (me?['pos'] != null) s.netFor(latLngOf(me!['pos'])).catchError((_) {});
      _connect();
    } catch (e) {
      setState(() => error = '${s.t('offline')}: $e');
    }
  }

  void _connect() {
    final s = AppScope.of(context);
    final id = s.session?.scope; // the crew account belongs to one ambulance
    ch?.close();
    poll?.cancel();
    if (id == null) return;
    ch = s.api.live('/ws/ambulance/$id', (m) {
      if (m['type'] == 'voice' && mounted) {
        final msg = m['message'] as String;
        setState(() => voiceMsg = msg);
        s.voice.say(msg, 'en');
      }
      if (m['type'] == 'update') _refresh();
    });
    poll = Timer.periodic(const Duration(seconds: 2), (_) => _refresh());
    _refresh();
  }

  Future<void> _refresh() async {
    final s = AppScope.of(context);
    try {
      final t = await s.api.get('/api/ambulances/${s.session?.scope}/trip');
      if (mounted) {
        setState(() {
          trip = t as Map<String, dynamic>?;
          error = null;
        });
        if (trip?['pos'] != null) s.netFor(latLngOf(trip!['pos'])).catchError((_) {});
      }
    } catch (e) {
      if (mounted) setState(() => error = '${s.t('offline')}: $e');
    }
  }

  Future<void> _toggleGps(bool on) async {
    final s = AppScope.of(context);
    gpsSub?.cancel();
    gpsSub = null;
    setState(() {
      shareGps = on;
      gpsError = null;
    });
    if (!on) return;
    final problem = await Gps.problem();
    if (problem != null) {
      setState(() {
        shareGps = false;
        gpsError = problem;
      });
      return;
    }
    gpsSub = Gps.stream().listen((f) {
      // Every 1 to 2 seconds is enough for smooth tracking.
      if (DateTime.now().difference(_lastSent) < const Duration(milliseconds: 1500)) return;
      _lastSent = DateTime.now();
      s.netFor((f.lat, f.lng)).catchError((_) {});
      s.api.post('/api/ambulances/${s.session?.scope}/location',
          {'lat': f.lat, 'lng': f.lng, 'heading': f.heading, 'speed_kmph': f.speedKmph}).catchError((_) => null);
    }, onError: (e) => setState(() => gpsError = '$e'));
  }

  @override
  void dispose() {
    ch?.close();
    poll?.cancel();
    gpsSub?.cancel();
    super.dispose();
  }

  Future<void> _status(String st) async {
    final s = AppScope.of(context);
    try {
      await s.api.post('/api/emergencies/${trip!['id']}/status/$st');
      await _refresh();
    } on ApiException catch (e) {
      setState(() => error = e.message);
    }
  }

  @override
  Widget build(BuildContext context) {
    final s = AppScope.of(context);
    final t = trip;
    return ListView(padding: const EdgeInsets.all(16), children: [
      Builder(builder: (_) {
        final mine = ambulances.where((a) => a['id'] == s.session?.scope).firstOrNull;
        return Text('Ambulance: ${mine == null ? s.session?.scope ?? '' : '${mine['vehicle_no']} (${mine['type']})'}',
            style: const TextStyle(fontWeight: FontWeight.w600));
      }),
      SwitchListTile(
        contentPadding: EdgeInsets.zero,
        title: const Text('Share this phone\'s GPS'),
        subtitle: Text(gpsError ?? (shareGps ? 'Sending position every 1-2 s' : 'Off: in the demo the server simulates the drive')),
        value: shareGps,
        onChanged: _toggleGps,
      ),
      SwitchListTile(
        contentPadding: EdgeInsets.zero,
        title: const Text('Voice'),
        value: s.voice.enabled,
        onChanged: (v) => setState(() => s.voice.enabled = v),
      ),
      if (voiceMsg != null)
        Card(color: const Color(0xFFFFF5F5), child: ListTile(leading: const Icon(Icons.volume_up), title: Text(voiceMsg!))),
      if (error != null) Text(error!, style: const TextStyle(color: Colors.red)),
      if (t == null) const Padding(padding: EdgeInsets.all(24), child: Text('No active trip.', textAlign: TextAlign.center)),
      if (t != null) ..._trip(context, t),
    ]);
  }

  List<Widget> _trip(BuildContext context, Map<String, dynamic> t) {
    final s = AppScope.of(context);
    final p = t['profile'] as Map<String, dynamic>?;
    final h = t['hospital_info'] as Map<String, dynamic>?;
    final status = t['status'] as String;
    final eta = (t['eta_s'] as num?) ?? 0;
    final route = t['route'] as Map<String, dynamic>?;
    final amb = t['ambulance'] as Map<String, dynamic>?;
    Widget kv(String k, String? v) => Padding(
          padding: const EdgeInsets.symmetric(vertical: 2),
          child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
            SizedBox(width: 110, child: Text(k, style: const TextStyle(color: Colors.black54))),
            Expanded(child: Text(v == null || v.isEmpty ? '–' : v)),
          ]),
        );
    return [
      Text('${t['id']} · ${status.replaceAll('_', ' ')}', style: Theme.of(context).textTheme.titleLarge),
      Text(eta > 0 ? '${eta ~/ 60} min ${(eta % 60).round()} s' : '–', style: const TextStyle(fontSize: 32, fontWeight: FontWeight.bold)),
      Text(status == 'to_hospital' ? 'to ${h?['name'] ?? 'hospital'} (${t['hospital_status']})' : 'to patient'),
      const SizedBox(height: 8),
      kv('Priority', '${t['priority']} · ${t['specialty']}'),
      kv('Patient', p == null ? 'No profile' : '${p['name']}, ${p['blood_group']}'),
      if (p != null) kv('Allergies', p['allergies'] as String?),
      if (p != null) kv('Conditions', '${p['conditions']} · ${p['medicines']}'),
      if (p != null) kv('Landmark', p['landmark'] as String?),
      if (p != null && (p['photo_url'] as String? ?? '').isNotEmpty) Image.network(p['photo_url'] as String, height: 160),
      Wrap(spacing: 8, children: [
        if ((t['caller_phone'] as String? ?? '').isNotEmpty)
          OutlinedButton.icon(onPressed: () => openUri(context, 'tel:${t['caller_phone']}'), icon: const Icon(Icons.call), label: const Text('Caller')),
        if (h != null && (h['phone'] as String? ?? '').isNotEmpty)
          OutlinedButton.icon(onPressed: () => openUri(context, 'tel:${h['phone']}'), icon: const Icon(Icons.local_hospital), label: const Text('Hospital')),
      ]),
      const SizedBox(height: 8),
      if (status == 'arrived')
        FilledButton(key: const Key('toHospital'), onPressed: () => _status('to_hospital'), child: const Text('Patient on board – go to hospital')),
      if (status == 'to_hospital')
        FilledButton(style: FilledButton.styleFrom(backgroundColor: Colors.green), onPressed: () => _status('reached'), child: const Text('Reached hospital')),
      if (s.net != null)
        Card(
          clipBehavior: Clip.antiAlias,
          child: CityMap(
            net: s.net!,
            route: [for (final q in (route?['points'] as List? ?? const [])) latLngOf(q)],
            markers: [
              MapMarker(MarkerKind.patient, latLngOf(t['pos'])),
              if (h != null) MapMarker(MarkerKind.hospital, latLngOf(h['pos'])),
              if (amb != null) MapMarker(MarkerKind.ambulance, latLngOf(amb['pos'])),
            ],
          ),
        ),
      const SizedBox(height: 8),
      VitalsForm(emergencyId: t['id'] as String),
    ];
  }
}

class VitalsForm extends StatefulWidget {
  const VitalsForm({super.key, required this.emergencyId});
  final String emergencyId;
  @override
  State<VitalsForm> createState() => _VitalsFormState();
}

class _VitalsFormState extends State<VitalsForm> {
  static const numeric = {'spo2': 'SpO2 %', 'pulse': 'Pulse /min', 'resp_rate': 'Breathing /min', 'temp_c': 'Temperature °C', 'sugar_mgdl': 'Blood sugar mg/dL'};
  static const text = {'bp': 'Blood pressure (120/80)', 'ecg': 'ECG'};
  static const levels = ['Alert', 'Responds to voice', 'Responds to pain', 'Unresponsive'];
  final fields = <String, TextEditingController>{};
  String consciousness = levels.first;
  String? sent;

  TextEditingController _c(String k) => fields.putIfAbsent(k, TextEditingController.new);

  @override
  void dispose() {
    for (final c in fields.values) {
      c.dispose();
    }
    super.dispose();
  }

  Future<void> _send() async {
    final body = <String, dynamic>{'consciousness': consciousness};
    for (final k in numeric.keys) {
      final v = num.tryParse(_c(k).text.trim());
      if (v != null) body[k] = k == 'temp_c' ? v.toDouble() : v.round();
    }
    for (final k in text.keys) {
      if (_c(k).text.trim().isNotEmpty) body[k] = _c(k).text.trim();
    }
    try {
      await AppScope.of(context).api.post('/api/emergencies/${widget.emergencyId}/vitals', body);
      setState(() => sent = 'Sent to hospital at ${TimeOfDay.now().format(context)}');
    } catch (e) {
      setState(() => sent = 'Not sent: $e');
    }
  }

  @override
  Widget build(BuildContext context) {
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text('Record vitals', style: Theme.of(context).textTheme.titleMedium),
          Wrap(spacing: 12, children: [
            for (final e in numeric.entries)
              SizedBox(width: 150, child: TextField(controller: _c(e.key), decoration: InputDecoration(labelText: e.value),
                  keyboardType: const TextInputType.numberWithOptions(decimal: true))),
            for (final e in text.entries)
              SizedBox(width: 150, child: TextField(controller: _c(e.key), decoration: InputDecoration(labelText: e.value))),
          ]),
          DropdownButton<String>(
            value: consciousness,
            items: [for (final l in levels) DropdownMenuItem(value: l, child: Text(l))],
            onChanged: (v) => setState(() => consciousness = v ?? levels.first),
          ),
          Row(children: [
            FilledButton(onPressed: _send, child: const Text('Send to hospital')),
            const SizedBox(width: 8),
            if (sent != null) Expanded(child: Text(sent!, style: const TextStyle(color: Colors.black54))),
          ]),
          const Text('A doctor reviews the readings and confirms the care needed. Normal readings do not rule out a serious illness.',
              style: TextStyle(fontSize: 12, color: Colors.black54)),
        ]),
      ),
    );
  }
}
