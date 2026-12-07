import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:visio_mobile/api.dart';
import 'package:visio_mobile/store.dart';

class MemoryStore implements SessionStore {
  Map<String, dynamic>? saved;
  @override
  Future<Session> load() async => saved == null ? Session() : Session.fromJson(saved!);
  @override
  Future<void> save(Session session) async => saved = jsonDecode(jsonEncode(session.toJson())) as Map<String, dynamic>;
}

http.Response json(Object body, [int status = 200]) =>
    http.Response(jsonEncode(body), status, headers: {'content-type': 'application/json'});

const sealed =
    'ZGVmZ2hpamtsbW5voQxYzF0Qqw5uqvqpgYsCZlP19J01t_yQowRjeVwBnfftO8R1cEeDr9qj7FGdN-b3uwoltV64HOuxFA5WfI-LsJ2zW086krWFZVgiMp9uqGkFQWX_8eTY';
const fresh = 'https://quiet-river-test.trycloudflare.com';

Session signedIn() => Session(
  address: 'https://old.trycloudflare.com',
  accessToken: 'a1',
  refreshToken: 'r1',
  key: Uint8List.fromList(List.generate(32, (i) => i)),
);

void main() {
  test('signs in and remembers the session', () async {
    final store = MemoryStore();
    final api = Api(
      Session(address: 'https://pc.example.com'),
      store,
      client: MockClient((r) async {
        expect(r.url.path, '/api/v1/auth/mobile-login');
        expect(r.headers.containsKey('Authorization'), isFalse);
        return json({
          'access_token': 'a',
          'refresh_token': 'r',
          'user': {'username': 'owner', 'name': 'Owner', 'role': 'admin'},
        });
      }),
    );
    await api.signIn('owner', 'secret');
    expect(api.session.signedIn, isTrue);
    expect((await store.load()).user!.canAcknowledge, isTrue);
  });

  test('shows the PC\'s message when sign-in fails', () async {
    final api = Api(
      Session(address: 'https://pc.example.com'),
      MemoryStore(),
      client: MockClient(
        (_) async => json({
          'error': {'code': 'INVALID_CREDENTIALS', 'message': 'wrong username or password'},
        }, 401),
      ),
    );
    await expectLater(api.signIn('a', 'b'), throwsA(predicate((e) => '$e' == 'wrong username or password')));
  });

  test('refreshes an expired token once and repeats the request', () async {
    final seen = <String>[];
    final api = Api(
      signedIn(),
      MemoryStore(),
      client: MockClient((r) async {
        seen.add('${r.url.path} ${r.headers['Authorization'] ?? ''}');
        if (r.url.path.endsWith('mobile-refresh')) return json({'access_token': 'a2', 'refresh_token': 'r2'});
        return r.headers['Authorization'] == 'Bearer a2' ? json({'items': []}) : json({'error': {}}, 401);
      }),
    );
    expect(await api.cameras(), isEmpty);
    expect(seen, ['/api/v1/cameras Bearer a1', '/api/v1/auth/mobile-refresh ', '/api/v1/cameras Bearer a2']);
  });

  test('signs out when the refresh token is no longer accepted', () async {
    final api = Api(signedIn(), MemoryStore(), client: MockClient((_) async => json({'error': {}}, 401)));
    await expectLater(api.cameras(), throwsA(isA<SignedOutException>()));
    expect(api.session.signedIn, isFalse);
    expect(api.session.address, isNotNull);
  });

  test('finds the PC at its new address when the old one stops answering', () async {
    final store = MemoryStore();
    final api = Api(
      signedIn(),
      store,
      client: MockClient((r) async {
        if (r.url.host == 'old.trycloudflare.com') return http.Response('<html>tunnel gone</html>', 530);
        if (r.url.host == 'ntfy.sh') return http.Response(jsonEncode({'event': 'message', 'message': sealed}), 200);
        expect(r.url.host, Uri.parse(fresh).host);
        return json({'items': []});
      }),
    );
    expect(await api.cameras(), isEmpty);
    expect(api.session.address, fresh);
    expect((await store.load()).address, fresh);
    expect(api.session.signedIn, isTrue);
  });

  test('stays signed in while the PC is off', () async {
    final api = Api(signedIn(), MemoryStore(), client: MockClient((r) async => throw http.ClientException('down')));
    await expectLater(api.cameras(), throwsA(isA<UnreachableException>()));
    expect(api.session.signedIn, isTrue);
  });
}
