import 'package:material_ui/material_ui.dart';
import 'package:url_launcher/url_launcher.dart';

import 'api.dart';
import 'city_map.dart';
import 'crew/crew_screen.dart';
import 'driver/driver_screen.dart';
import 'i18n.dart';
import 'patient/patient_screen.dart';
import 'settings.dart';
import 'voice.dart';

enum Role { patient, crew, driver }

/// Shared by every screen: settings, server connection, voice and the road map.
class AppState extends ChangeNotifier {
  AppState(this.settings) : api = Api(settings.server);
  final Settings settings;
  Api api;
  final Voice voice = Voice();
  RoadNet? net;
  String? netError;

  String get lang => settings.language;
  String t(String key) => tr(lang, key);

  void setLanguage(String l) {
    settings.language = l;
    notifyListeners();
  }

  void setServer(String url) {
    settings.server = url;
    api = Api(settings.server);
    net = null;
    loadNetwork();
    notifyListeners();
  }

  Future<void> loadNetwork() async {
    try {
      net = RoadNet.fromJson(await api.get('/api/network') as Map<String, dynamic>);
      netError = null;
    } catch (e) {
      netError = '${t('offline')}: $e';
    }
    notifyListeners();
  }
}

class AppScope extends InheritedNotifier<AppState> {
  const AppScope({super.key, required AppState state, required super.child}) : super(notifier: state);
  static AppState of(BuildContext c) => c.dependOnInheritedWidgetOfExactType<AppScope>()!.notifier!;
}

Future<void> openUri(BuildContext context, String uri) async {
  var ok = false;
  try {
    ok = await launchUrl(Uri.parse(uri));
  } catch (_) {}
  if (!ok && context.mounted) {
    ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Could not open $uri')));
  }
}

class SmartAmbulanceApp extends StatefulWidget {
  const SmartAmbulanceApp({super.key, required this.settings, this.role});
  final Settings settings;

  /// Fixed role for the separate patient / crew / driver builds; null shows a picker.
  final Role? role;

  @override
  State<SmartAmbulanceApp> createState() => _SmartAmbulanceAppState();
}

class _SmartAmbulanceAppState extends State<SmartAmbulanceApp> {
  late final AppState state = AppState(widget.settings)..loadNetwork();

  @override
  Widget build(BuildContext context) {
    return AppScope(
      state: state,
      child: MaterialApp(
        title: 'Smart Ambulance',
        debugShowCheckedModeBanner: false,
        theme: ThemeData(
          colorScheme: ColorScheme.fromSeed(seedColor: const Color(0xFFE03131)),
          useMaterial3: true,
        ),
        home: _Home(fixedRole: widget.role),
      ),
    );
  }
}

class _Home extends StatefulWidget {
  const _Home({this.fixedRole});
  final Role? fixedRole;
  @override
  State<_Home> createState() => _HomeState();
}

class _HomeState extends State<_Home> {
  Role? role;

  @override
  void initState() {
    super.initState();
    role = widget.fixedRole;
  }

  @override
  Widget build(BuildContext context) {
    final s = AppScope.of(context);
    final saved = s.settings.role;
    role ??= saved == null ? null : Role.values.where((r) => r.name == saved).firstOrNull;
    final r = role;
    if (r == null) {
      return _RolePicker(onPick: (x) {
        s.settings.role = x.name;
        setState(() => role = x);
      });
    }
    final title = {Role.patient: 'SOS', Role.crew: 'Ambulance crew', Role.driver: 'Driver'}[r]!;
    return Scaffold(
      appBar: AppBar(
        title: Text(title),
        actions: [
          IconButton(
            tooltip: s.t('settings'),
            icon: const Icon(Icons.settings),
            onPressed: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => SettingsScreen(
                onChangeRole: widget.fixedRole != null ? null : () => setState(() { role = null; s.settings.role = null; })))),
          ),
        ],
      ),
      body: SafeArea(
        child: switch (r) {
          Role.patient => const PatientScreen(),
          Role.crew => const CrewScreen(),
          Role.driver => const DriverScreen(),
        },
      ),
    );
  }
}

class _RolePicker extends StatelessWidget {
  const _RolePicker({required this.onPick});
  final void Function(Role) onPick;

  @override
  Widget build(BuildContext context) {
    Widget tile(Role r, IconData icon, String title, String sub) => Card(
          child: ListTile(
            leading: Icon(icon, size: 36),
            title: Text(title, style: const TextStyle(fontWeight: FontWeight.w600)),
            subtitle: Text(sub),
            onTap: () => onPick(r),
          ),
        );
    return Scaffold(
      appBar: AppBar(title: const Text('Smart Ambulance')),
      body: ListView(padding: const EdgeInsets.all(16), children: [
        const Text('Who is using this phone?', style: TextStyle(fontSize: 18)),
        const SizedBox(height: 12),
        tile(Role.patient, Icons.sos, 'Patient or family', 'Send an SOS and track the ambulance'),
        tile(Role.crew, Icons.local_hospital, 'Ambulance crew', 'Route, patient details, vitals'),
        tile(Role.driver, Icons.directions_car, 'Driver', 'Hear an alert when an ambulance is behind you'),
      ]),
    );
  }
}

class SettingsScreen extends StatefulWidget {
  const SettingsScreen({super.key, this.onChangeRole});
  final VoidCallback? onChangeRole;
  @override
  State<SettingsScreen> createState() => _SettingsScreenState();
}

class _SettingsScreenState extends State<SettingsScreen> {
  TextEditingController? _server;

  @override
  void dispose() {
    _server?.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final s = AppScope.of(context);
    final server = _server ??= TextEditingController(text: s.settings.server);
    return Scaffold(
      appBar: AppBar(title: Text(s.t('settings'))),
      body: ListView(padding: const EdgeInsets.all(16), children: [
        Text(s.t('language'), style: Theme.of(context).textTheme.titleMedium),
        const SizedBox(height: 8),
        SegmentedButton<String>(
          segments: [for (final e in languages.entries) ButtonSegment(value: e.key, label: Text(e.value))],
          selected: {s.lang},
          onSelectionChanged: (v) => s.setLanguage(v.first),
        ),
        const SizedBox(height: 24),
        TextField(
          controller: server,
          decoration: InputDecoration(labelText: s.t('server'), helperText: 'For example http://192.168.1.20:8000'),
          keyboardType: TextInputType.url,
        ),
        const SizedBox(height: 8),
        Align(
          alignment: Alignment.centerLeft,
          child: FilledButton(
            onPressed: () {
              s.setServer(server.text);
              ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('Saved')));
            },
            child: const Text('Save'),
          ),
        ),
        if (s.netError != null) Padding(padding: const EdgeInsets.only(top: 8), child: Text(s.netError!, style: const TextStyle(color: Colors.red))),
        if (widget.onChangeRole != null) ...[
          const SizedBox(height: 24),
          OutlinedButton(
            onPressed: () {
              widget.onChangeRole!();
              Navigator.of(context).pop();
            },
            child: const Text('Change who uses this phone'),
          ),
        ],
      ]),
    );
  }
}
