/// The PC's REST API as seen through the remote gateway: sign-in with bearer tokens, token refresh, and finding the PC
/// again when its address changed.
library;

import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;

import 'models.dart';
import 'rendezvous.dart';
import 'store.dart';

class ApiException implements Exception {
  ApiException(this.message, {this.status});
  final String message;
  final int? status;
  @override
  String toString() => message;
}

/// The PC did not answer: switched off, no internet, or the address is old.
class UnreachableException extends ApiException {
  UnreachableException() : super('Cannot reach the PC. Check that it is on and connected to the internet.');
}

class SignedOutException extends ApiException {
  SignedOutException() : super('Your session ended. Sign in again.', status: 401);
}

class Api extends ChangeNotifier {
  Api(
    this.session,
    this.store, {
    http.Client? client,
    this.rendezvousBase = defaultRendezvousBase,
    DateTime Function()? clock,
  }) : _client = client ?? http.Client(),
       _now = clock ?? DateTime.now;

  final Session session;
  final SessionStore store;
  final String rendezvousBase;
  final http.Client _client;
  final DateTime Function() _now;
  Future<bool>? _refreshing;
  DateTime? _lookedUp;

  static const _timeout = Duration(seconds: 20);

  Future<void> _changed() async {
    await store.save(session);
    notifyListeners();
  }

  Future<void> pair(String address, Uint8List? key) async {
    session
      ..signOut()
      ..address = address
      ..key = key;
    _pictures.clear();
    _lookedUp = null;
    await _changed();
  }

  /// Back to the first screen: forgets the PC.
  Future<void> unpair() async {
    session
      ..signOut()
      ..address = null
      ..key = null;
    _pictures.clear();
    await _changed();
  }

  /// Asks where the PC is now. True when the address changed. At most once in 20 s.
  Future<bool> findAgain() async {
    final key = session.key;
    final last = _lookedUp;
    if (key == null || (last != null && _now().difference(last) < const Duration(seconds: 20))) return false;
    _lookedUp = _now();
    final found = await latestAddress(key, _client, base: rendezvousBase);
    if (found == null || found == session.address) return false;
    session.address = found;
    await _changed();
    return true;
  }

  Future<http.Response> _send(String method, String path, {Object? body, bool auth = true}) async {
    final address = session.address;
    if (address == null) throw ApiException('Connect to your PC first');
    final request = http.Request(method, Uri.parse('$address$path'));
    request.headers['Accept'] = 'application/json';
    if (auth && session.accessToken != null) request.headers['Authorization'] = 'Bearer ${session.accessToken}';
    if (body != null) {
      request.headers['Content-Type'] = 'application/json';
      request.body = jsonEncode(body);
    }
    final http.Response response;
    try {
      response = await http.Response.fromStream(await _client.send(request).timeout(_timeout)).timeout(_timeout);
    } catch (_) {
      throw UnreachableException();
    }
    // The server answers errors as JSON; anything else (Cloudflare's own error page, another site) is not our PC.
    final ours = (response.headers['content-type'] ?? '').contains('application/json');
    if (response.statusCode >= 400 && !ours) throw UnreachableException();
    return response;
  }

  /// [_send], looking the PC up again once when it does not answer.
  Future<http.Response> _reach(String method, String path, {Object? body, bool auth = true}) async {
    try {
      return await _send(method, path, body: body, auth: auth);
    } on UnreachableException {
      if (!await findAgain()) rethrow;
      return _send(method, path, body: body, auth: auth);
    }
  }

  static ApiException _error(http.Response response) {
    String? message;
    try {
      final body = jsonDecode(utf8.decode(response.bodyBytes));
      message = (body['error'] ?? body['detail']?['error'])?['message'] as String?;
    } catch (_) {
      message = null;
    }
    return ApiException(
      message ?? 'The PC answered with an error (${response.statusCode})',
      status: response.statusCode,
    );
  }

  static Map<String, dynamic> _json(http.Response response) =>
      jsonDecode(utf8.decode(response.bodyBytes)) as Map<String, dynamic>;

  Future<void> signIn(String username, String password, {String device = 'Android phone'}) async {
    final response = await _reach(
      'POST',
      '/api/v1/auth/mobile-login',
      body: {'username': username, 'password': password, 'device_name': device},
      auth: false,
    );
    if (response.statusCode != 200) throw _error(response);
    final data = _json(response);
    session
      ..accessToken = data['access_token'] as String
      ..refreshToken = data['refresh_token'] as String
      ..user = User.fromJson(data['user'] as Map<String, dynamic>);
    await _changed();
  }

  Future<void> signOut() async {
    session.signOut();
    _pictures.clear();
    await _changed();
  }

  Future<bool> _refresh() => _refreshing ??= () async {
    try {
      final response = await _reach(
        'POST',
        '/api/v1/auth/mobile-refresh',
        body: {'refresh_token': session.refreshToken},
        auth: false,
      );
      if (response.statusCode == 401) return false;
      if (response.statusCode != 200) throw _error(response);
      final data = _json(response);
      session
        ..accessToken = data['access_token'] as String
        ..refreshToken = data['refresh_token'] as String;
      await store.save(session);
      return true;
    } finally {
      _refreshing = null;
    }
  }();

  Future<http.Response> _authorized(String method, String path, {Object? body}) async {
    if (!session.signedIn) throw SignedOutException();
    var response = await _reach(method, path, body: body);
    if (response.statusCode == 401) {
      if (!await _refresh()) {
        await signOut();
        throw SignedOutException();
      }
      response = await _reach(method, path, body: body);
    }
    if (response.statusCode >= 300) throw _error(response);
    return response;
  }

  Future<List<Camera>> cameras() async {
    final data = _json(await _authorized('GET', '/api/v1/cameras?limit=500'));
    return [for (final c in data['items'] as List) Camera.fromJson(c as Map<String, dynamic>)];
  }

  Future<List<VmsEvent>> events({int limit = 50}) async {
    final data = _json(await _authorized('GET', '/api/v1/events?limit=$limit'));
    return [for (final e in data['items'] as List) VmsEvent.fromJson(e as Map<String, dynamic>)];
  }

  Future<Overview> overview() async {
    final cams = await cameras();
    final latest = await events();
    final stats = _json(await _authorized('GET', '/api/v1/events/stats?range=24h'));
    return Overview(cameras: cams, events: latest, events24h: stats['total'] as int? ?? 0);
  }

  Future<VmsEvent> acknowledge(String id) async =>
      VmsEvent.fromJson(_json(await _authorized('PATCH', '/api/v1/events/$id', body: {'status': 'acknowledged'})));

  final Map<String, Uint8List> _pictures = {};

  /// An event's picture (kept for the last 60). [path] is the event's snapshot_url.
  Future<Uint8List> picture(String path) async {
    final cached = _pictures[path];
    if (cached != null) return cached;
    if (!path.startsWith('/api/v1/events/')) throw ApiException('No picture');
    // pictures are not JSON, so this does not go through the "is it our PC" check of _send
    Future<http.Response> get() async {
      try {
        return await _client
            .get(Uri.parse('${session.address}$path'), headers: {'Authorization': 'Bearer ${session.accessToken}'})
            .timeout(_timeout);
      } catch (_) {
        throw UnreachableException();
      }
    }

    var response = await get();
    if (response.statusCode == 401 && await _refresh()) response = await get();
    if (response.statusCode != 200) throw ApiException('No picture', status: response.statusCode);
    if (_pictures.length >= 60) _pictures.remove(_pictures.keys.first);
    return _pictures[path] = response.bodyBytes;
  }
}
