/// The server address typed by the user or read from a QR code. On the local network plain http is allowed; from
/// outside only https, so a password never crosses the internet unencrypted.
library;

/// Names and addresses that cannot be reached from the internet.
bool isLocalHost(String host) {
  final h = host.toLowerCase();
  if (h.startsWith('[')) return RegExp(r'^\[(::1\]|f[cd][0-9a-f]{2}:|fe[89ab][0-9a-f]:)').hasMatch(h);
  final ip = RegExp(r'^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$').firstMatch(h);
  if (ip != null) {
    final a = int.parse(ip[1]!), b = int.parse(ip[2]!);
    return a == 10 ||
        a == 127 ||
        (a == 192 && b == 168) ||
        (a == 172 && b >= 16 && b <= 31) ||
        (a == 169 && b == 254) ||
        (a == 100 && b >= 64 && b <= 127);
  }
  return !h.contains('.') || h.endsWith('.local') || h.endsWith('.lan');
}

/// 'client1.example.com' → 'https://client1.example.com'. Throws [FormatException] with a message for the user.
/// The result is the server's origin (no path).
String normalizeAddress(String raw) {
  final text = raw.trim();
  if (text.isEmpty) throw const FormatException('Enter the server address');
  final match = RegExp(
    r'^(?:(https?)://)?(\[[0-9a-fA-F:]+\]|[A-Za-z0-9._-]+)(:\d{1,5})?(/api/v1)?/*$',
    caseSensitive: false,
  ).firstMatch(text);
  if (match == null) throw const FormatException('That does not look like a server address');
  final host = match[2]!;
  final local = isLocalHost(host);
  final scheme = match[1]?.toLowerCase() ?? (local ? 'http' : 'https');
  if (scheme == 'http' && !local) {
    throw const FormatException('An address outside your network must start with https://');
  }
  return '$scheme://$host${match[3] ?? ''}';
}
