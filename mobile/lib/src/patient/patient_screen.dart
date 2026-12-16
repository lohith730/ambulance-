import 'dart:async';

import 'package:material_ui/material_ui.dart';

import '../api.dart';
import '../app.dart';
import '../city_map.dart';
import '../location.dart';
import 'first_aid.dart';

/// One-tap SOS, then live tracking of the ambulance.
class PatientScreen extends StatefulWidget {
  const PatientScreen({super.key});
  @override
  State<PatientScreen> createState() => _PatientScreenState();
}

class _PatientScreenState extends State<PatientScreen> {
  List<Map<String, dynamic>> profiles = [];
  LatLng? pos;
  bool family = false;
  int? countdown;
  Timer? _timer;
  String? error;
  String? smsBody;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) => _loadProfiles());
  }

  Future<void> _loadProfiles() async {
    final s = AppScope.of(context);
    try {
      final list = (await s.api.get('/api/profiles') as List).cast<Map<String, dynamic>>();
      setState(() => profiles = list);
      // Only profiles this phone number may use come back; pick its own one first.
      if (!list.any((p) => p['id'] == s.settings.profileId)) {
        final own = list.where((p) => p['own'] == true).firstOrNull ?? list.firstOrNull;
        s.settings.profileId = own?['id'] as String?;
      }
    } catch (_) {}
  }

  @override
  void dispose() {
    _timer?.cancel();
    super.dispose();
  }

  Future<void> _useGps() async {
    final problem = await Gps.problem();
    if (problem != null) {
      setState(() => error = problem);
      return;
    }
    final f = await Gps.once();
    setState(() {
      pos = (f.lat, f.lng);
      error = null;
    });
    _prepare();
  }

  /// Start loading the roads, hospitals and demo ambulances for this place on the server, so they
  /// are ready (or nearly) when the countdown ends. Anywhere in India works.
  Future<bool> _prepare() async {
    final p = pos;
    if (p == null) return true;
    try {
      await AppScope.of(context).netFor(p, prepare: true);
      return true;
    } on ApiException catch (e) {
      if (mounted) setState(() => error = e.message);  // outside India, no roads there, or map service busy
      return false;
    } catch (_) {
      return true;  // no internet: the SOS step below offers the SMS
    }
  }

  void _press() {
    if (pos == null && !family) {
      setState(() => error = AppScope.of(context).t('setLocation'));
      return;
    }
    // Five seconds to cancel a press by mistake.
    setState(() {
      countdown = 5;
      error = null;
    });
    _timer = Timer.periodic(const Duration(seconds: 1), (t) {
      if (!mounted) return;
      if (countdown! <= 1) {
        t.cancel();
        setState(() => countdown = null);
        _send();
      } else {
        setState(() => countdown = countdown! - 1);
      }
    });
  }

  void _cancel() {
    _timer?.cancel();
    setState(() => countdown = null);
  }

  Future<void> _send() async {
    final s = AppScope.of(context);
    if (pos != null && !family && !await _prepare()) return;
    if (!mounted) return;
    final body = <String, dynamic>{
      'profile_id': s.settings.profileId,
      'language': s.lang,
      'source': family ? 'family' : 'app',
      'booked_by': family ? 'Relative (via app)' : '',
      if (pos != null && !family) 'lat': pos!.$1,
      if (pos != null && !family) 'lng': pos!.$2,
    };
    try {
      final r = await s.api.post('/api/sos', body, Api.slow) as Map<String, dynamic>;
      s.settings.setTrip(r['id'] as String, r['code'] as String);
      if (mounted) setState(() {});
      if (mounted) await openUri(context, 'tel:108');
    } on ApiException catch (e) {
      setState(() => error = e.message);
    } catch (_) {
      // No internet: prepare the SMS with location and profile ID for the user to send.
      final p = pos;
      setState(() => smsBody = 'SOS ${s.settings.profileId ?? '-'}${p == null ? '' : ' ${p.$1.toStringAsFixed(5)},${p.$2.toStringAsFixed(5)}'}');
    }
  }

  @override
  Widget build(BuildContext context) {
    final s = AppScope.of(context);
    if (s.settings.tripCode != null) {
      return TripView(
        id: s.settings.tripId!,
        code: s.settings.tripCode!,
        onDone: () => setState(() => s.settings.setTrip(null, null)),
      );
    }
    if (countdown != null) {
      return Center(
        child: Column(mainAxisSize: MainAxisSize.min, children: [
          Text('${s.t('sending')} $countdown…', style: const TextStyle(fontSize: 26)),
          if (s.netLoading) Padding(padding: const EdgeInsets.only(top: 12), child: _AreaStatus(s)),
          const SizedBox(height: 24),
          FilledButton(
            style: FilledButton.styleFrom(backgroundColor: Colors.red, padding: const EdgeInsets.symmetric(horizontal: 48, vertical: 20)),
            onPressed: _cancel,
            child: Text(s.t('cancel'), style: const TextStyle(fontSize: 24)),
          ),
        ]),
      );
    }
    final net = s.net;
    return ListView(padding: const EdgeInsets.all(16), children: [
      if (smsBody != null)
        Card(
          color: Colors.orange.shade50,
          child: Padding(
            padding: const EdgeInsets.all(12),
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text(s.t('sms'), style: const TextStyle(fontWeight: FontWeight.bold)),
              SelectableText(smsBody!),
              const SizedBox(height: 8),
              Wrap(spacing: 8, children: [
                FilledButton(onPressed: () => openUri(context, 'sms:108?body=${Uri.encodeComponent(smsBody!)}'), child: Text(s.t('sms'))),
                OutlinedButton(onPressed: () => openUri(context, 'tel:108'), child: Text(s.t('call108'))),
              ]),
            ]),
          ),
        ),
      Row(children: [
        Text('${s.t('profile')}: '),
        Expanded(
          child: DropdownButton<String?>(
            isExpanded: true,
            value: profiles.any((p) => p['id'] == s.settings.profileId) ? s.settings.profileId : null,
            items: [
              DropdownMenuItem(value: null, child: Text(s.t('noProfile'))),
              for (final p in profiles) DropdownMenuItem(value: p['id'] as String, child: Text('${p['name']}')),
            ],
            onChanged: (v) => setState(() => s.settings.profileId = v),
          ),
        ),
      ]),
      CheckboxListTile(
        contentPadding: EdgeInsets.zero,
        value: family,
        title: Text(s.t('family')),
        onChanged: (v) => setState(() => family = v ?? false),
      ),
      Center(
        child: SizedBox(
          width: 200,
          height: 200,
          child: FilledButton(
            key: const Key('sos'),
            style: FilledButton.styleFrom(backgroundColor: const Color(0xFFE03131), shape: const CircleBorder(), elevation: 6),
            onPressed: _press,
            child: Text(s.t('sos'), style: const TextStyle(fontSize: 52, fontWeight: FontWeight.w800, color: Colors.white)),
          ),
        ),
      ),
      const SizedBox(height: 8),
      Text(s.t('sosHint'), textAlign: TextAlign.center, style: const TextStyle(color: Colors.black54)),
      if (error != null) Padding(padding: const EdgeInsets.only(top: 8), child: Text(error!, style: const TextStyle(color: Colors.red))),
      const SizedBox(height: 12),
      Row(children: [
        Expanded(child: Text(pos == null ? s.t('setLocation') : '${pos!.$1.toStringAsFixed(5)}, ${pos!.$2.toStringAsFixed(5)}')),
        TextButton.icon(onPressed: _useGps, icon: const Icon(Icons.my_location), label: Text(s.t('useGps'))),
      ]),
      if (s.netLoading || s.netAreaName != null) Padding(padding: const EdgeInsets.only(bottom: 8), child: _AreaStatus(s)),
      if (net != null)
        Card(
          clipBehavior: Clip.antiAlias,
          child: CityMap(
            net: net,
            markers: [if (pos != null) MapMarker(MarkerKind.patient, pos!, 'You')],
            onTap: (p) {
              setState(() => pos = p);
              _prepare();
            },
          ),
        )
      else
        Text(s.netError ?? 'Loading map…'),
    ]);
  }
}

/// "Loading the roads around you…" while the server loads a new place, then its name.
class _AreaStatus extends StatelessWidget {
  const _AreaStatus(this.s);
  final AppState s;
  @override
  Widget build(BuildContext context) => Row(mainAxisSize: MainAxisSize.min, children: [
        s.netLoading
            ? const SizedBox(width: 16, height: 16, child: CircularProgressIndicator(strokeWidth: 2))
            : const Icon(Icons.place, size: 18, color: Colors.black54),
        const SizedBox(width: 8),
        Flexible(
            child: Text(s.netLoading ? s.t('loadingArea') : '${s.t('areaLoaded')}: ${s.netAreaName}',
                key: const Key('areaStatus'), style: const TextStyle(color: Colors.black54))),
      ]);
}

/// What the patient and family see: the ambulance on the map with its arrival time.
class TripView extends StatefulWidget {
  const TripView({super.key, required this.id, required this.code, required this.onDone});
  final String id, code;
  final VoidCallback onDone;
  @override
  State<TripView> createState() => _TripViewState();
}

class _TripViewState extends State<TripView> {
  static const steps = ['assigned', 'on_the_way', 'arrived', 'to_hospital', 'reached'];
  LiveChannel? ch;
  Map<String, dynamic>? trip;
  bool ended = false, connected = false;
  DateTime lastMessage = DateTime.now();
  String? specialty;
  Timer? _tick;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    ch ??= AppScope.of(context).api.live('/ws/track/${widget.code}', _onEvent, onConnected: (c) {
      if (mounted) setState(() => connected = c);
    });
    _tick ??= Timer.periodic(const Duration(seconds: 1), (_) => mounted ? setState(() {}) : null);
  }

  void _onEvent(Map<String, dynamic> m) {
    if (!mounted) return;
    lastMessage = DateTime.now();
    if (m['type'] == 'update') {
      final t = m['trip'] as Map<String, dynamic>;
      // The tracking update says which first-aid steps fit; no other medical detail comes here.
      setState(() {
        trip = t;
        specialty = t['specialty'] as String? ?? specialty;
      });
      // A trip in a place loaded on demand: show that place's roads.
      AppScope.of(context).netFor(latLngOf(t['patient_pos'])).catchError((_) {});
    } else if (m['type'] == 'ended') {
      ch?.close();
      setState(() => ended = true);
    }
  }

  @override
  void dispose() {
    ch?.close();
    _tick?.cancel();
    super.dispose();
  }

  String _fmt(num s) {
    final v = s.round();
    return v < 60 ? '$v s' : '${v ~/ 60} min ${(v % 60).toString().padLeft(2, '0')} s';
  }

  @override
  Widget build(BuildContext context) {
    final s = AppScope.of(context);
    final t = trip;
    final status = ended ? 'reached' : (t?['status'] as String? ?? 'requested');
    final idx = steps.indexOf(status);
    final amb = t?['ambulance'] as Map<String, dynamic>?;
    final hosp = t?['hospital'] as Map<String, dynamic>?;
    final eta = (t?['eta_s'] as num?) ?? 0;
    int? age;
    if (amb != null && t != null) {
      age = ((t['server_time'] as num) - (amb['last_update'] as num)).round() + DateTime.now().difference(lastMessage).inSeconds;
    }
    return ListView(padding: const EdgeInsets.all(16), children: [
      Text('✅ ${s.t('sent')}', style: Theme.of(context).textTheme.titleLarge),
      if (!connected && !ended) Text(s.t('offline'), style: const TextStyle(color: Colors.orange)),
      const SizedBox(height: 8),
      Text(eta > 0 && status != 'arrived' ? _fmt(eta) : s.t('st_$status'),
          key: const Key('eta'), style: const TextStyle(fontSize: 36, fontWeight: FontWeight.bold)),
      Text(status == 'to_hospital' && hosp != null ? '${s.t('eta')} · ${hosp['name']}' : s.t('eta'),
          style: const TextStyle(color: Colors.black54)),
      const SizedBox(height: 8),
      Row(children: [
        for (var i = 0; i < steps.length; i++)
          Expanded(
            child: Container(
              margin: const EdgeInsets.all(2),
              padding: const EdgeInsets.symmetric(vertical: 6),
              decoration: BoxDecoration(
                color: i < idx ? const Color(0xFFD3F9D8) : i == idx ? const Color(0xFF1971C2) : const Color(0xFFE9ECEF),
                borderRadius: BorderRadius.circular(6),
              ),
              child: Text(s.t('st_${steps[i]}'), textAlign: TextAlign.center,
                  style: TextStyle(fontSize: 11, color: i == idx ? Colors.white : Colors.black87)),
            ),
          ),
      ]),
      if (amb != null) ...[
        ListTile(contentPadding: EdgeInsets.zero, title: Text('${s.t('vehicle')}: ${amb['vehicle_no']}'),
            subtitle: Text('${s.t('lastUpdate')}: $age ${s.t('secondsAgo')}${(age ?? 0) > 15 ? ' ⚠️' : ''}')),
        Wrap(spacing: 8, children: [
          if ((amb['crew_phone'] as String? ?? '').isNotEmpty)
            FilledButton.icon(onPressed: () => openUri(context, 'tel:${amb['crew_phone']}'), icon: const Icon(Icons.call), label: Text(s.t('callCrew'))),
          OutlinedButton(onPressed: () => openUri(context, 'tel:108'), child: Text(s.t('call108'))),
        ]),
      ],
      if (ended) ...[
        const SizedBox(height: 12),
        Text(s.t('ended')),
        const SizedBox(height: 8),
        FilledButton(onPressed: widget.onDone, child: Text(s.t('newSos'))),
      ],
      if (s.net != null && t != null)
        Card(
          clipBehavior: Clip.antiAlias,
          child: CityMap(
            net: s.net!,
            route: [for (final p in (t['route'] as List? ?? const [])) latLngOf(p)],
            markers: [
              MapMarker(MarkerKind.patient, latLngOf(t['patient_pos'])),
              if (hosp != null) MapMarker(MarkerKind.hospital, latLngOf(hosp['pos'])),
              if (amb != null) MapMarker(MarkerKind.ambulance, latLngOf(amb['pos'])),
            ],
          ),
        ),
      if (!ended) ...[
        const SizedBox(height: 8),
        Text(s.t('firstAid'), style: Theme.of(context).textTheme.titleMedium),
        for (final (i, step) in firstAidFor(specialty).indexed) Text('${i + 1}. $step'),
        Text(s.t('firstAidNote'), style: const TextStyle(fontSize: 12, color: Colors.black54)),
        TextButton(onPressed: widget.onDone, child: Text(s.t('newSos'))),
      ],
    ]);
  }
}
