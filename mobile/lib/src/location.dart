import 'dart:async';

import 'package:geolocator/geolocator.dart';

class Fix {
  const Fix(this.lat, this.lng, {this.heading = 0, this.speedKmph = 0, this.accuracyM});
  final double lat, lng, heading, speedKmph;
  final double? accuracyM;
}

/// Phone GPS, with a clear reason when it cannot be used.
class Gps {
  static Future<String?> problem() async {
    if (!await Geolocator.isLocationServiceEnabled()) return 'Location is turned off on this phone.';
    var p = await Geolocator.checkPermission();
    if (p == LocationPermission.denied) p = await Geolocator.requestPermission();
    if (p == LocationPermission.denied) return 'Location permission was refused.';
    if (p == LocationPermission.deniedForever) return 'Location permission is off. Turn it on in the phone settings.';
    return null;
  }

  static Fix _fix(Position p) => Fix(p.latitude, p.longitude,
      heading: p.heading < 0 ? 0 : p.heading, speedKmph: p.speed < 0 ? 0 : p.speed * 3.6, accuracyM: p.accuracy);

  static Future<Fix> once() async =>
      _fix(await Geolocator.getCurrentPosition(locationSettings: const LocationSettings(accuracy: LocationAccuracy.high)));

  /// Updates while moving; [distanceM] 0 gives every fix (about every 1-2 s).
  static Stream<Fix> stream({int distanceM = 0}) => Geolocator.getPositionStream(
          locationSettings: LocationSettings(accuracy: LocationAccuracy.bestForNavigation, distanceFilter: distanceM))
      .map(_fix);
}
