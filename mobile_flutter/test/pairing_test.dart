// The vectors below were produced by the PC's code (backend/app/remote/pairing.py and rendezvous.py) with the key
// 0,1,…,31: both sides must keep speaking the same format.
import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:visio_mobile/pairing.dart';
import 'package:visio_mobile/rendezvous.dart';

final key = Uint8List.fromList(List.generate(32, (i) => i));
const code =
    'visiovms:eyJ2IjoxLCJ1IjoiaHR0cHM6Ly9xdWlldC1yaXZlci10ZXN0LnRyeWNsb3VkZmxhcmUuY29tIiwiayI6IkFBRUNBd1FGQmdjSUNRb0xEQTBPRHhBUkVoTVVGUllYR0JrYUd4d2RIaDg9In0=';
const topic = 'vmsc22bc2c1614ba75137bc30c2a881ad42';
const sealed =
    'ZGVmZ2hpamtsbW5voQxYzF0Qqw5uqvqpgYsCZlP19J01t_yQowRjeVwBnfftO8R1cEeDr9qj7FGdN-b3uwoltV64HOuxFA5WfI-LsJ2zW086krWFZVgiMp9uqGkFQWX_8eTY';
const url = 'https://quiet-river-test.trycloudflare.com';

void main() {
  test('reads the QR code made by the PC', () {
    final pairing = Pairing.parse(code);
    expect(pairing.address, url);
    expect(pairing.key, key);
  });
  test('refuses other codes', () {
    String make(Map<String, Object> data) => 'visiovms:${base64Url.encode(utf8.encode(jsonEncode(data)))}';
    for (final bad in [
      'https://example.com',
      'visiovms:???',
      make({'v': 2, 'u': url, 'k': base64Url.encode(key)}),
      make({'v': 1, 'u': 'http://evil.example.com', 'k': base64Url.encode(key)}),
      make({'v': 1, 'u': url, 'k': 'AAAA'}),
      make({'v': 1}),
    ]) {
      expect(() => Pairing.parse(bad), throwsFormatException, reason: bad);
    }
  });
  test('opens the address announced by the PC, and nothing else', () {
    expect(rendezvousTopic(key), topic);
    final found = openAnnouncement(key, sealed)!;
    expect((found.url, found.ts), (url, 1800000000));
    expect(openAnnouncement(Uint8List(32), sealed), isNull);
    expect(openAnnouncement(key, sealed.replaceRange(40, 41, sealed[40] == 'A' ? 'B' : 'A')), isNull);
    expect(openAnnouncement(key, 'hello'), isNull);
  });
  test('takes the newest readable message of the topic', () async {
    final client = MockClient((request) async {
      expect(request.url.toString(), 'https://ntfy.sh/$topic/json?poll=1&since=all');
      return http.Response(
        [
          jsonEncode({'event': 'open'}),
          jsonEncode({'event': 'message', 'message': 'forged'}),
          jsonEncode({'event': 'message', 'message': sealed}),
          'not json',
        ].join('\n'),
        200,
      );
    });
    expect(await latestAddress(key, client), url);
    expect(await latestAddress(key, MockClient((_) async => http.Response('', 429))), isNull);
  });
}
