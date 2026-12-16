import 'dart:convert';

import 'package:flutter_secure_storage/flutter_secure_storage.dart';

/// A signed-in account, as the server returned it.
class Session {
  const Session({required this.role, required this.scope, required this.name, required this.token});
  factory Session.fromJson(Map<String, dynamic> j) =>
      Session(role: j['role'] as String, scope: (j['scope'] ?? '') as String, name: (j['name'] ?? '') as String, token: j['token'] as String);

  /// patient, crew or driver.
  final String role;

  /// The patient's phone, the crew's ambulance id or the anonymous driver id.
  final String scope;
  final String name;
  final String token;

  Map<String, dynamic> toJson() => {'role': role, 'scope': scope, 'name': name, 'token': token};
}

/// Keeps sign-in tokens in the phone's secure store (Android Keystore, iOS Keychain), not in
/// plain app settings.
class SessionStore {
  SessionStore([FlutterSecureStorage? storage]) : _s = storage ?? const FlutterSecureStorage();
  final FlutterSecureStorage _s;
  static const _key = 'sessions';

  Future<Map<String, Session>> load() async {
    try {
      final raw = await _s.read(key: _key);
      if (raw == null) return {};
      final m = jsonDecode(raw) as Map<String, dynamic>;
      return {for (final e in m.entries) e.key: Session.fromJson(e.value as Map<String, dynamic>)};
    } catch (_) {
      return {};
    }
  }

  Future<void> save(Map<String, Session> sessions) =>
      _s.write(key: _key, value: jsonEncode({for (final e in sessions.entries) e.key: e.value.toJson()}));
}
