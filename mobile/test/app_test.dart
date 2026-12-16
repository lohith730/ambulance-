import 'dart:convert';

import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:material_ui/material_ui.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:smart_ambulance/src/app.dart';
import 'package:smart_ambulance/src/api.dart';
import 'package:smart_ambulance/src/auth.dart';
import 'package:smart_ambulance/src/city_map.dart';
import 'package:smart_ambulance/src/i18n.dart';
import 'package:smart_ambulance/src/patient/first_aid.dart';
import 'package:smart_ambulance/src/settings.dart';

final network = {
  'name': 'Simulated grid',
  'segments': [
    {'id': 'a>b', 'free_flow': 50, 'main': true, 'points': [[17.43, 78.44], [17.43, 78.45]]},
    {'id': 'b>c', 'free_flow': 30, 'main': false, 'points': [[17.43, 78.45], [17.42, 78.45]]},
  ],
};

/// A place loaded on demand (Delhi), as the server describes it.
final delhiArea = {'id': 'R1', 'name': 'Connaught Place', 'center': [28.63, 77.21], 'bbox': [28.6, 77.18, 28.66, 77.24]};
final delhiNetwork = {
  'name': 'Connaught Place',
  'area': 'R1',
  'segments': [
    {'id': 'R1.a>R1.b', 'free_flow': 50, 'main': true, 'points': [[28.63, 77.20], [28.63, 77.22]]},
    {'id': 'R1.b>R1.c', 'free_flow': 30, 'main': false, 'points': [[28.63, 77.22], [28.62, 77.22]]},
  ],
};

/// A fake central server that records what the app sends. Only [token] is accepted as signed in.
class FakeServer {
  final requests = <http.Request>[];
  String token = 'tok-patient';

  /// Places the server has loaded; prepare adds Delhi.
  final areas = <Map<String, dynamic>>[];
  String? ambulanceArea;
  MockClient get client => MockClient((r) async {
        requests.add(r);
        Object? body;
        final signedIn = r.headers['Authorization'] == 'Bearer $token';
        switch (r.url.path) {
          case '/api/network':
            body = r.url.queryParameters['area'] == 'R1' ? delhiNetwork : network;
          case '/api/areas':
            body = {'auto': true, 'areas': areas, 'base': 'Simulated grid'};
          case '/api/areas/prepare':
            if (!signedIn) return http.Response('{"detail":"not signed in"}', 401);
            if (areas.isEmpty) areas.add(delhiArea);
            body = {'area': delhiArea};
          case '/api/auth/config':
            body = {'demo': true, 'demo_password': 'demo', 'sms_signin': true};
          case '/api/auth/otp':
            body = {'sent': true, 'demo_code': '123456'};
          case '/api/auth/otp/verify':
            final b = jsonDecode(r.body) as Map<String, dynamic>;
            if (b['code'] != '123456') return http.Response('{"detail":"wrong code"}', 401);
            body = {'token': token, 'role': 'patient', 'scope': '9848000001', 'name': '9848000001'};
          case '/api/auth/login':
            final b = jsonDecode(r.body) as Map<String, dynamic>;
            body = b['user'] == 'hospital-H1'
                ? {'token': 'tok-h', 'role': 'hospital', 'scope': 'H1', 'name': 'H1'}
                : {'token': token, 'role': 'crew', 'scope': 'A2', 'name': 'Crew TS09'};
          case '/api/auth/driver':
            body = {'token': token, 'role': 'driver', 'scope': 'Dabc123', 'name': ''};
          case '/api/profiles':
            if (!signedIn) return http.Response('{"detail":"not signed in"}', 401);
            body = [{'id': 'P1', 'name': 'Ravi Kumar', 'own': true}];
          case '/api/sos':
            if (!signedIn) return http.Response('{"detail":"not signed in"}', 401);
            body = {'id': 'E1', 'code': 'abc', 'call': '108', 'sms_fallback': 'SOS P1 17.43,78.44'};
          case '/api/ambulances':
            body = [{'id': 'A2', 'vehicle_no': 'TS09 EM 1082', 'type': 'ALS', 'status': 'free',
              'pos': ambulanceArea == 'R1' ? [28.63, 77.21] : [17.43, 78.44]}];
          case '/api/ambulances/A2/trip':
            body = null;
          default:
            return http.Response('{"detail":"not found"}', 404);
        }
        return http.Response(jsonEncode(body), 200, headers: {'content-type': 'application/json'});
      });
  List<http.Request> to(String path) => requests.where((r) => r.url.path == path).toList();
}

Future<FakeServer> pumpApp(WidgetTester tester, Role role,
    {Map<String, Session> sessions = const {}, void Function(FakeServer)? setup}) async {
  SharedPreferences.setMockInitialValues({});
  FlutterSecureStorage.setMockInitialValues(
      {if (sessions.isNotEmpty) 'sessions': jsonEncode({for (final e in sessions.entries) e.key: e.value.toJson()})});
  final server = FakeServer();
  setup?.call(server);
  Api.clientFactory = () => server.client;
  final settings = await Settings.load();
  await tester.pumpWidget(SmartAmbulanceApp(settings: settings, role: role));
  await tester.pumpAndSettle();
  return server;
}

const patientSession = Session(role: 'patient', scope: '9848000001', name: '9848000001', token: 'tok-patient');

Future<FakeServer> pumpPatient(WidgetTester tester) => pumpApp(tester, Role.patient, sessions: {'patient': patientSession});

void main() {
  tearDown(() => Api.clientFactory = null);

  test('every Telugu and Hindi string has an English original, and key screens are translated', () {
    for (final lang in ['te', 'hi']) {
      for (final key in ['sos', 'cancel', 'sent', 'call108', 'eta', 'driverAlert', 'st_on_the_way', 'st_reached']) {
        expect(hasOwn(lang, key), isTrue, reason: '$lang missing $key');
      }
    }
    expect(tr('te', 'no_such_key'), 'no_such_key');
    expect(tr('xx', 'sos'), 'SOS');
    expect(englishKeys, contains('driverAlert'));
  });

  test('map projection keeps shape and round-trips', () {
    final net = RoadNet.fromJson(network);
    final p = Projection(net, const Size(400, 400));
    final a = p.toScreen((17.43, 78.44)), b = p.toScreen((17.43, 78.45)), c = p.toScreen((17.42, 78.45));
    expect((a.dy - b.dy).abs(), lessThan(1e-6)); // same latitude, same height
    // 0.01° of longitude is shorter than 0.01° of latitude at 17° N.
    expect((b.dx - a.dx) / (c.dy - b.dy), closeTo(0.954, 0.01));
    final back = p.toLatLng(p.toScreen((17.425, 78.447)));
    expect(back.$1, closeTo(17.425, 1e-9));
    expect(back.$2, closeTo(78.447, 1e-9));
  });

  test('first aid falls back to general steps', () {
    expect(firstAidFor('cardiology').first, contains('Sit'));
    expect(firstAidFor(null), firstAid['default']);
  });

  testWidgets('SOS waits 5 seconds and can be cancelled', (tester) async {
    final server = await pumpPatient(tester);
    await tester.tap(find.byType(CheckboxListTile)); // family booking: saved address, no GPS needed
    await tester.pump();
    await tester.tap(find.byKey(const Key('sos')));
    await tester.pump();
    expect(find.text('Sending SOS in 5…'), findsOneWidget);
    await tester.pump(const Duration(seconds: 2));
    expect(find.text('Sending SOS in 3…'), findsOneWidget);
    await tester.tap(find.text('Cancel'));
    await tester.pump(const Duration(seconds: 6));
    expect(server.to('/api/sos'), isEmpty);
    expect(find.byKey(const Key('sos')), findsOneWidget);
  });

  testWidgets('SOS sends profile, language and family booking after the countdown', (tester) async {
    final server = await pumpPatient(tester);
    await tester.tap(find.byType(CheckboxListTile));
    await tester.pump();
    await tester.tap(find.byKey(const Key('sos')));
    for (var i = 0; i < 6; i++) {
      await tester.pump(const Duration(seconds: 1));
    }
    final sent = server.to('/api/sos');
    expect(sent, hasLength(1));
    final body = jsonDecode(sent.single.body) as Map<String, dynamic>;
    expect(body['profile_id'], 'P1');
    expect(body['source'], 'family');
    expect(body['language'], 'en');
    expect(body.containsKey('lat'), isFalse); // family booking uses the saved address
    await tester.pump(const Duration(milliseconds: 100));
    expect(find.textContaining('Help is on the way'), findsOneWidget);
    await tester.pumpWidget(const SizedBox()); // close the tracking socket
  });

  testWidgets('SOS without a location asks for one', (tester) async {
    final server = await pumpPatient(tester);
    await tester.tap(find.byKey(const Key('sos')));
    await tester.pump();
    expect(find.text('Tap the map to set where you are, or use GPS.'), findsWidgets);
    expect(server.to('/api/sos'), isEmpty);
  });

  testWidgets('a patient signs in with phone and SMS code, then the token goes with each request', (tester) async {
    final server = await pumpApp(tester, Role.patient);
    expect(find.byKey(const Key('sos')), findsNothing);
    expect(find.text('Call 108'), findsOneWidget); // an emergency never waits for sign-in
    await tester.enterText(find.byKey(const Key('phone')), '98480 00001');
    await tester.tap(find.byKey(const Key('sendCode')));
    await tester.pumpAndSettle();
    expect(find.textContaining('Your code is 123456'), findsOneWidget);
    await tester.enterText(find.byKey(const Key('code')), '000000');
    await tester.tap(find.byKey(const Key('verify')));
    await tester.pumpAndSettle();
    expect(find.text('wrong code'), findsOneWidget);
    await tester.enterText(find.byKey(const Key('code')), '123456');
    await tester.tap(find.byKey(const Key('verify')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('sos')), findsOneWidget);
    expect(server.to('/api/profiles').last.headers['Authorization'], 'Bearer tok-patient');
    final saved = await const FlutterSecureStorage().read(key: 'sessions');
    expect(saved, contains('tok-patient')); // kept in the secure store, not in app settings
    final prefs = await SharedPreferences.getInstance();
    expect(prefs.getKeys().map(prefs.get).join(), isNot(contains('tok-patient')));
  });

  testWidgets('an expired sign-in returns to the sign-in screen', (tester) async {
    SharedPreferences.setMockInitialValues({});
    final server = await pumpApp(tester, Role.patient,
        sessions: {'patient': const Session(role: 'patient', scope: '1', name: '1', token: 'old')});
    expect(server.to('/api/profiles').single.headers['Authorization'], 'Bearer old');
    expect(find.byKey(const Key('phone')), findsOneWidget);
    expect(find.byKey(const Key('sos')), findsNothing);
  });

  testWidgets('the crew app accepts only crew accounts and uses the account\'s ambulance', (tester) async {
    final server = await pumpApp(tester, Role.crew);
    await tester.enterText(find.byKey(const Key('user')), 'hospital-H1');
    await tester.enterText(find.byKey(const Key('password')), 'demo');
    await tester.tap(find.byKey(const Key('login')));
    await tester.pumpAndSettle();
    expect(find.text('This app is for ambulance crew accounts.'), findsOneWidget);
    await tester.enterText(find.byKey(const Key('user')), 'crew-A2');
    await tester.tap(find.byKey(const Key('login')));
    await tester.pumpAndSettle();
    expect(find.text('Ambulance: TS09 EM 1082 (ALS)'), findsOneWidget);
    expect(server.to('/api/ambulances/A2/trip'), isNotEmpty);
    await tester.pumpWidget(const SizedBox()); // stop polling and the socket
  });

  testWidgets('a patient in a new place: its roads load first, then the SOS goes with the location', (tester) async {
    final server = await pumpPatient(tester);
    await tester.ensureVisible(find.byType(CityMap));
    await tester.tapAt(tester.getTopLeft(find.byType(CityMap)) + const Offset(60, 40));  // a place the server has no area for yet
    await tester.pumpAndSettle();
    expect(server.to('/api/areas/prepare'), hasLength(1));
    expect(server.requests.where((r) => r.url.queryParameters['area'] == 'R1'), hasLength(1));
    expect(find.text('Roads and demo ambulances loaded for: Connaught Place'), findsOneWidget);
    await tester.ensureVisible(find.byKey(const Key('sos')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('sos')));
    for (var i = 0; i < 6; i++) {
      await tester.pump(const Duration(seconds: 1));
    }
    await tester.pumpAndSettle(const Duration(milliseconds: 100));
    final body = jsonDecode(server.to('/api/sos').single.body) as Map<String, dynamic>;
    expect(body['lat'], isA<num>());
    await tester.pumpWidget(const SizedBox());
  });

  testWidgets('the crew app shows the roads of the place its ambulance is in', (tester) async {
    final server = await pumpApp(tester, Role.crew,
        sessions: {'crew': const Session(role: 'crew', scope: 'A2', name: 'Crew', token: 'tok-patient')},
        setup: (s) => s..ambulanceArea = 'R1'..areas.add(delhiArea));
    await tester.pumpAndSettle();
    expect(server.requests.where((r) => r.url.queryParameters['area'] == 'R1'), hasLength(1));
    expect(server.to('/api/areas/prepare'), isEmpty);  // only the patient's SOS loads new places
    await tester.pumpWidget(const SizedBox());
  });

  testWidgets('the driver app gets an anonymous id without asking anything', (tester) async {
    final server = await pumpApp(tester, Role.driver);
    expect(server.to('/api/auth/driver'), hasLength(1));
    expect(find.byKey(const Key('phone')), findsNothing);
    expect(find.byKey(const Key('user')), findsNothing);
    await tester.pumpWidget(const SizedBox());
  });
}
