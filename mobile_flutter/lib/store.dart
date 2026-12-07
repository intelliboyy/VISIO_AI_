/// What the phone remembers, in the Android keystore-backed secure storage.
library;

import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter_secure_storage/flutter_secure_storage.dart';

import 'models.dart';

class Session {
  Session({this.address, this.key, this.accessToken, this.refreshToken, this.user});
  String? address;
  Uint8List? key;
  String? accessToken, refreshToken;
  User? user;
  bool get signedIn => accessToken != null && refreshToken != null;

  void signOut() {
    accessToken = refreshToken = null;
    user = null;
  }

  Map<String, dynamic> toJson() => {
    'address': address,
    'key': key == null ? null : base64Encode(key!),
    'access': accessToken,
    'refresh': refreshToken,
    'user': user?.toJson(),
  };

  factory Session.fromJson(Map<String, dynamic> j) => Session(
    address: j['address'] as String?,
    key: j['key'] == null ? null : base64Decode(j['key'] as String),
    accessToken: j['access'] as String?,
    refreshToken: j['refresh'] as String?,
    user: j['user'] == null ? null : User.fromJson(j['user'] as Map<String, dynamic>),
  );
}

abstract class SessionStore {
  Future<Session> load();
  Future<void> save(Session session);
}

class SecureSessionStore implements SessionStore {
  static const _name = 'visio.session';
  final FlutterSecureStorage _storage = const FlutterSecureStorage();

  @override
  Future<Session> load() async {
    try {
      final raw = await _storage.read(key: _name);
      return raw == null ? Session() : Session.fromJson(jsonDecode(raw) as Map<String, dynamic>);
    } catch (_) {
      return Session(); // unreadable (e.g. restored backup on a new phone): pair again
    }
  }

  @override
  Future<void> save(Session session) => _storage.write(key: _name, value: jsonEncode(session.toJson()));
}
