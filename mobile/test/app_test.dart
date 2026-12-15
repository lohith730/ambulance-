import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:material_ui/material_ui.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:smart_ambulance/src/app.dart';
import 'package:smart_ambulance/src/api.dart';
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

/// A fake central server that records what the app sends.
class FakeServer {
  final requests = <http.Request>[];
  MockClient get client => MockClient((r) async {
        requests.add(r);
        Object? body;
        switch (r.url.path) {
          case '/api/network':
            body = network;
          case '/api/profiles':
            body = [{'id': 'P1', 'name': 'Ravi Kumar'}];
          case '/api/sos':
            body = {'id': 'E1', 'code': 'abc', 'call': '108', 'sms_fallback': 'SOS P1 17.43,78.44'};
          default:
            return http.Response('{"detail":"not found"}', 404);
        }
        return http.Response(jsonEncode(body), 200, headers: {'content-type': 'application/json'});
      });
  List<http.Request> to(String path) => requests.where((r) => r.url.path == path).toList();
}

Future<FakeServer> pumpPatient(WidgetTester tester) async {
  SharedPreferences.setMockInitialValues({});
  final server = FakeServer();
  Api.clientFactory = () => server.client;
  final settings = await Settings.load();
  await tester.pumpWidget(SmartAmbulanceApp(settings: settings, role: Role.patient));
  await tester.pumpAndSettle();
  return server;
}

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
}
