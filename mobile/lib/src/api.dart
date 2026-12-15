import 'dart:async';
import 'dart:convert';

import 'package:http/http.dart' as http;
import 'package:web_socket_channel/web_socket_channel.dart';

class ApiException implements Exception {
  ApiException(this.status, this.message);
  final int status;
  final String message;
  @override
  String toString() => message;
}

/// Calls to the central server.
class Api {
  Api(this.base, {http.Client? client}) : _client = client ?? clientFactory?.call() ?? http.Client();

  /// Tests swap in a fake server here.
  static http.Client Function()? clientFactory;
  final String base;
  final http.Client _client;
  static const timeout = Duration(seconds: 10);

  Uri _u(String path) => Uri.parse('$base$path');

  Future<dynamic> get(String path) async => _decode(await _client.get(_u(path)).timeout(timeout));

  Future<dynamic> post(String path, [Map<String, dynamic>? body]) async => _decode(await _client
      .post(_u(path), headers: {'Content-Type': 'application/json'}, body: jsonEncode(body ?? {}))
      .timeout(timeout));

  dynamic _decode(http.Response r) {
    final data = r.body.isEmpty ? null : jsonDecode(utf8.decode(r.bodyBytes));
    if (r.statusCode >= 400) {
      final msg = data is Map && data['detail'] != null ? '${data['detail']}' : 'Server error ${r.statusCode}';
      throw ApiException(r.statusCode, msg);
    }
    return data;
  }

  /// A live channel that reconnects by itself. [onEvent] gets each JSON message.
  LiveChannel live(String path, void Function(Map<String, dynamic>) onEvent, {void Function(bool)? onConnected}) =>
      LiveChannel(Uri.parse(base.replaceFirst(RegExp(r'^http'), 'ws') + path), onEvent, onConnected);
}

class LiveChannel {
  LiveChannel(this.uri, this.onEvent, this.onConnected) {
    _open();
  }
  final Uri uri;
  final void Function(Map<String, dynamic>) onEvent;
  final void Function(bool)? onConnected;
  WebSocketChannel? _ch;
  StreamSubscription? _sub;
  bool _closed = false;
  Timer? _retry;

  /// Set when the server closed for good (for example, a tracking link for an ended trip).
  bool ended = false;

  Future<void> _open() async {
    if (_closed) return;
    try {
      final ch = WebSocketChannel.connect(uri);
      _ch = ch;
      await ch.ready;
      onConnected?.call(true);
      _sub = ch.stream.listen(
        (m) {
          final d = jsonDecode(m as String);
          if (d is Map<String, dynamic>) onEvent(d);
        },
        onDone: () {
          onConnected?.call(false);
          if (ch.closeCode == 4404) {
            // The server does not know this link any more (the trip is over).
            ended = true;
            onEvent({'type': 'ended'});
            return;
          }
          _later();
        },
        onError: (_) {
          onConnected?.call(false);
          _later();
        },
        cancelOnError: true,
      );
    } catch (_) {
      onConnected?.call(false);
      _later();
    }
  }

  void _later() {
    if (_closed || ended) return;
    _retry?.cancel();
    _retry = Timer(const Duration(seconds: 2), _open);
  }

  void close() {
    _closed = true;
    _retry?.cancel();
    _sub?.cancel();
    _ch?.sink.close();
  }
}
