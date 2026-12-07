import 'package:flutter_test/flutter_test.dart';
import 'package:visio_mobile/address.dart';

void main() {
  test('local network uses http, the outside https', () {
    expect(normalizeAddress('192.168.1.20:8000'), 'http://192.168.1.20:8000');
    expect(normalizeAddress('http://10.0.2.2:8000/api/v1/'), 'http://10.0.2.2:8000');
    expect(normalizeAddress(' client1.example.com '), 'https://client1.example.com');
  });
  test('plain http outside the network and junk are refused', () {
    for (final bad in [
      'http://client1.example.com',
      'http://203.0.113.5:8000',
      '',
      'a b',
      'http://u:p@192.168.1.2',
      'ftp://x.example.com',
      'https://x.example.com/path',
      'https://x.example.com?a=1',
    ]) {
      expect(() => normalizeAddress(bad), throwsFormatException, reason: bad);
    }
    expect(isLocalHost('192.168.1.2.example.com'), isFalse);
    expect(isLocalHost('172.20.1.1'), isTrue);
  });
}
