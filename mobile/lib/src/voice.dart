import 'package:flutter_tts/flutter_tts.dart';

/// Spoken alerts and route changes, so nobody needs to touch the phone.
class Voice {
  final FlutterTts _tts = FlutterTts();
  String? _lang;
  bool enabled = true;

  static const locales = {'en': 'en-IN', 'te': 'te-IN', 'hi': 'hi-IN'};

  Future<void> say(String text, String language) async {
    if (!enabled) return;
    try {
      final loc = locales[language] ?? 'en-IN';
      if (loc != _lang) {
        await _tts.setLanguage(loc);
        _lang = loc;
      }
      await _tts.stop();
      await _tts.speak(text);
    } catch (_) {
      // No speech engine (or language) on this device: the alert is still shown on screen.
    }
  }
}
