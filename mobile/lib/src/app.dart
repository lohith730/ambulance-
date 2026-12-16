import 'package:material_ui/material_ui.dart';
import 'package:url_launcher/url_launcher.dart';

import 'api.dart';
import 'auth.dart';
import 'city_map.dart';
import 'crew/crew_screen.dart';
import 'driver/driver_screen.dart';
import 'i18n.dart';
import 'patient/patient_screen.dart';
import 'settings.dart';
import 'sign_in.dart';
import 'voice.dart';

enum Role { patient, crew, driver }

/// Shared by every screen: settings, server connection, voice and the road map.
class AppState extends ChangeNotifier {
  AppState(this.settings, {SessionStore? store}) : store = store ?? SessionStore() {
    api = _makeApi();
  }
  final Settings settings;
  final SessionStore store;
  late Api api;

  /// Sign-ins by role (patient, crew, driver), loaded from the secure store at start.
  Map<String, Session> sessions = {};
  bool sessionsLoaded = false;

  /// The role the open screen is for; its token goes with every request.
  Role? activeRole;

  Session? get session => activeRole == null ? null : sessions[activeRole!.name];

  Api _makeApi() => Api(settings.server, token: () => session?.token, onUnauthorized: () {
        final r = activeRole;
        if (r != null && sessions.remove(r.name) != null) {
          store.save(sessions);
          notifyListeners();
        }
      });

  Future<void> loadSessions() async {
    sessions = await store.load();
    sessionsLoaded = true;
    notifyListeners();
  }

  void signedIn(Session s) {
    sessions[s.role] = s;
    store.save(sessions);
    notifyListeners();
  }

  void signOut() {
    final r = activeRole;
    if (r == null) return;
    sessions.remove(r.name);
    store.save(sessions);
    notifyListeners();
  }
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
    sessions.clear(); // sign-ins belong to the old server
    store.save(sessions);
    api = _makeApi();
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
  const SmartAmbulanceApp({super.key, required this.settings, this.role, this.store});
  final Settings settings;

  /// Where sign-ins are kept; tests pass an in-memory one.
  final SessionStore? store;

  /// Fixed role for the separate patient / crew / driver builds; null shows a picker.
  final Role? role;

  @override
  State<SmartAmbulanceApp> createState() => _SmartAmbulanceAppState();
}

class _SmartAmbulanceAppState extends State<SmartAmbulanceApp> {
  late final AppState state = AppState(widget.settings, store: widget.store)
    ..loadNetwork()
    ..loadSessions();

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
    s.activeRole = r;
    final title = {Role.patient: 'SOS', Role.crew: 'Ambulance crew', Role.driver: 'Driver'}[r]!;
    final Widget body;
    if (!s.sessionsLoaded) {
      body = const Center(child: CircularProgressIndicator());
    } else if (s.session == null) {
      body = SignInScreen(key: ValueKey('signin-${r.name}'), role: r);
    } else {
      body = switch (r) {
        // Keyed by account, so a different sign-in starts the screen afresh.
        Role.patient => PatientScreen(key: ValueKey('p-${s.session!.scope}')),
        Role.crew => CrewScreen(key: ValueKey('c-${s.session!.scope}')),
        Role.driver => DriverScreen(key: ValueKey('d-${s.session!.scope}')),
      };
    }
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
      body: SafeArea(child: body),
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
        if (s.session != null && s.session!.role != 'driver') ...[
          const SizedBox(height: 24),
          Text('${s.t('signedInAs')} ${s.session!.name}'),
          const SizedBox(height: 8),
          OutlinedButton(
            onPressed: () {
              s.signOut();
              Navigator.of(context).pop();
            },
            child: Text(s.t('signOut')),
          ),
        ],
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
