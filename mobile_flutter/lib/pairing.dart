/// The QR code shown by the PC (Settings → Remote access): "visiovms:" + base64url JSON {v, u: address, k: key}.
/// Same format as backend/app/remote/pairing.py.
library;

import 'dart:convert';
import 'dart:typed_data';

import 'address.dart';

const pairingPrefix = 'visiovms:';

class Pairing {
  const Pairing(this.address, this.key);
  final String address;

  /// 32 bytes; lets the app find the PC again after its address changed (rendezvous.dart).
  final Uint8List key;

  static Pairing parse(String code) {
    final text = code.trim();
    const wrong = FormatException('This is not a Visio-IT pairing code');
    if (!text.startsWith(pairingPrefix)) throw wrong;
    try {
      final data = jsonDecode(utf8.decode(base64Url.decode(base64Url.normalize(text.substring(pairingPrefix.length)))));
      final key = base64Url.decode(base64Url.normalize(data['k'] as String));
      if (data['v'] != 1 || key.length != 32) throw wrong;
      return Pairing(normalizeAddress(data['u'] as String), key);
    } on FormatException {
      throw wrong;
    } on TypeError {
      throw wrong;
    }
  }
}
