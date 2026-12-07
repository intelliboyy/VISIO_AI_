/// Finds the PC again after its temporary address changed: reads the encrypted message the PC posts on ntfy.sh.
/// Same format as backend/app/remote/rendezvous.py: topic and AES-256-GCM key are derived from the pairing key.
library;

import 'dart:convert';
import 'dart:typed_data';

import 'package:http/http.dart' as http;
import 'package:pointycastle/export.dart';

import 'address.dart';

const defaultRendezvousBase = 'https://ntfy.sh';

Uint8List _sha256(String label, Uint8List key) =>
    SHA256Digest().process(Uint8List.fromList([...utf8.encode(label), ...key]));

String rendezvousTopic(Uint8List key) =>
    'vms${_sha256('topic', key).map((b) => b.toRadixString(16).padLeft(2, '0')).join().substring(0, 32)}';

class Announcement {
  const Announcement(this.url, this.ts);
  final String url;
  final int ts;
}

/// Null when the message is not from our PC (wrong key, altered, or not ours at all).
Announcement? openAnnouncement(Uint8List key, String message) {
  try {
    final raw = base64Url.decode(base64Url.normalize(message.trim()));
    if (raw.length < 12 + 16) return null;
    final cipher = GCMBlockCipher(AESEngine())
      ..init(
        false,
        AEADParameters(
          KeyParameter(_sha256('enc', key)),
          128,
          raw.sublist(0, 12),
          Uint8List.fromList(utf8.encode(rendezvousTopic(key))),
        ),
      );
    final data = jsonDecode(utf8.decode(cipher.process(raw.sublist(12))));
    final url = normalizeAddress(data['url'] as String);
    if (!url.startsWith('https://')) return null;
    return Announcement(url, data['ts'] as int);
  } catch (_) {
    return null;
  }
}

/// The newest address the PC announced, or null.
Future<String?> latestAddress(Uint8List key, http.Client client, {String base = defaultRendezvousBase}) async {
  try {
    final response = await client
        .get(Uri.parse('$base/${rendezvousTopic(key)}/json?poll=1&since=all'))
        .timeout(const Duration(seconds: 10));
    if (response.statusCode != 200) return null;
    Announcement? newest;
    for (final line in const LineSplitter().convert(response.body)) {
      Object? row;
      try {
        row = jsonDecode(line);
      } on FormatException {
        continue;
      }
      if (row is! Map || row['event'] != 'message' || row['message'] is! String) continue;
      final found = openAnnouncement(key, row['message'] as String);
      if (found != null && (newest == null || found.ts > newest.ts)) newest = found;
    }
    return newest?.url;
  } catch (_) {
    return null;
  }
}
