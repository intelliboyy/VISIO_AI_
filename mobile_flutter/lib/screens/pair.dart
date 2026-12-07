import 'package:flutter/material.dart';
import 'package:mobile_scanner/mobile_scanner.dart';

import '../address.dart';
import '../api.dart';
import '../pairing.dart';
import '../theme.dart';

class PairScreen extends StatefulWidget {
  const PairScreen({super.key, required this.api});
  final Api api;
  @override
  State<PairScreen> createState() => _PairScreenState();
}

class _PairScreenState extends State<PairScreen> {
  final _address = TextEditingController();
  String? _error;

  @override
  void dispose() {
    _address.dispose();
    super.dispose();
  }

  Future<void> _scan() async {
    final code = await Navigator.of(context).push<String>(MaterialPageRoute(builder: (_) => const ScanScreen()));
    if (code == null || !mounted) return;
    try {
      final pairing = Pairing.parse(code);
      await widget.api.pair(pairing.address, pairing.key);
    } on FormatException catch (e) {
      setState(() => _error = e.message);
    }
  }

  Future<void> _manual() async {
    try {
      await widget.api.pair(normalizeAddress(_address.text), null);
    } on FormatException catch (e) {
      setState(() => _error = e.message);
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    body: SafeArea(
      child: ListView(
        padding: const EdgeInsets.all(24),
        children: [
          const SizedBox(height: 48),
          const Icon(Icons.videocam_outlined, size: 64, color: accent),
          const SizedBox(height: 16),
          Text('Visio-IT VMS', textAlign: TextAlign.center, style: Theme.of(context).textTheme.headlineMedium),
          const SizedBox(height: 12),
          const Text(
            'On the PC open Settings → Remote access → Connect a phone, then scan the code.',
            textAlign: TextAlign.center,
            style: TextStyle(color: muted),
          ),
          const SizedBox(height: 32),
          FilledButton.icon(
            onPressed: _scan,
            icon: const Icon(Icons.qr_code_scanner),
            label: const Text('Scan QR code'),
          ),
          if (_error != null)
            Padding(
              padding: const EdgeInsets.only(top: 16),
              child: Text(_error!, style: const TextStyle(color: bad)),
            ),
          const SizedBox(height: 32),
          ExpansionTile(
            title: const Text('Enter the address instead'),
            childrenPadding: const EdgeInsets.all(8),
            children: [
              TextField(
                controller: _address,
                keyboardType: TextInputType.url,
                autocorrect: false,
                decoration: const InputDecoration(
                  labelText: 'Server address',
                  hintText: 'https://… or 192.168.1.20:8000',
                ),
              ),
              const SizedBox(height: 12),
              OutlinedButton(onPressed: _manual, child: const Text('Continue')),
            ],
          ),
        ],
      ),
    ),
  );
}

class ScanScreen extends StatefulWidget {
  const ScanScreen({super.key});
  @override
  State<ScanScreen> createState() => _ScanScreenState();
}

class _ScanScreenState extends State<ScanScreen> {
  bool _done = false;

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(title: const Text('Scan the code on the PC')),
    body: MobileScanner(
      onDetect: (capture) {
        final code = capture.barcodes
            .map((b) => b.rawValue)
            .whereType<String>()
            .where((v) => v.startsWith(pairingPrefix))
            .firstOrNull;
        if (code != null && !_done) {
          _done = true;
          Navigator.of(context).pop(code);
        }
      },
      errorBuilder: (context, error) => const Center(
        child: Padding(
          padding: EdgeInsets.all(32),
          child: Text(
            'The camera cannot be used. Allow camera access for this app in the phone settings.',
            textAlign: TextAlign.center,
          ),
        ),
      ),
    ),
  );
}
