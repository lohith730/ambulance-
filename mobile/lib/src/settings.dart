import 'package:shared_preferences/shared_preferences.dart';

/// Values the user picks once and the app remembers.
class Settings {
  Settings._(this._p);
  final SharedPreferences _p;

  static Future<Settings> load() async => Settings._(await SharedPreferences.getInstance());

  static const defaultServer = String.fromEnvironment('SERVER_URL', defaultValue: 'http://localhost:8000');

  String get server => _p.getString('server') ?? defaultServer;
  set server(String v) => _p.setString('server', v.trim().replaceAll(RegExp(r'/+$'), ''));

  String get language => _p.getString('language') ?? 'en';
  set language(String v) => _p.setString('language', v);

  String? get role => _p.getString('role');
  set role(String? v) => v == null ? _p.remove('role') : _p.setString('role', v);

  String? get profileId => _p.getString('profileId');
  set profileId(String? v) => v == null ? _p.remove('profileId') : _p.setString('profileId', v);

  /// The trip in progress, so the tracking screen comes back after a restart.
  String? get tripId => _p.getString('tripId');
  String? get tripCode => _p.getString('tripCode');
  void setTrip(String? id, String? code) {
    if (id == null || code == null) {
      _p.remove('tripId');
      _p.remove('tripCode');
    } else {
      _p.setString('tripId', id);
      _p.setString('tripCode', code);
    }
  }
}
