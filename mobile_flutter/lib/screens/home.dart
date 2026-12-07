import 'dart:async';

import 'package:flutter/material.dart';

import '../api.dart';
import '../models.dart';
import '../theme.dart';
import 'widgets.dart';

/// Dashboard, events and settings; refreshed every 15 s while the app is in front.
class HomeScreen extends StatefulWidget {
  const HomeScreen({super.key, required this.api});
  final Api api;
  @override
  State<HomeScreen> createState() => _HomeScreenState();
}

class _HomeScreenState extends State<HomeScreen> with WidgetsBindingObserver {
  static const _every = Duration(seconds: 15);
  Overview? _data;
  String? _error;
  DateTime? _updated;
  Timer? _timer;
  bool _loading = false;
  int _tab = 0;
  bool _onlyNew = false;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    _start();
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    _timer?.cancel();
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      _start();
    } else {
      _timer?.cancel();
    }
  }

  void _start() {
    _timer?.cancel();
    _timer = Timer.periodic(_every, (_) => _load());
    _load();
  }

  Future<void> _load() async {
    if (_loading) return;
    _loading = true;
    try {
      final data = await widget.api.overview();
      if (!mounted) return;
      setState(() {
        _data = data;
        _error = null;
        _updated = DateTime.now();
      });
    } on SignedOutException {
      // the app switches to the sign-in screen
    } on ApiException catch (e) {
      if (mounted) setState(() => _error = e.message);
    } catch (_) {
      if (mounted) setState(() => _error = 'The PC sent something this app does not understand. Update both.');
    } finally {
      _loading = false;
    }
  }

  Future<void> _open(VmsEvent event) async {
    await showEvent(context, widget.api, event, _data!.cameraName(event.cameraId));
    await _load();
  }

  @override
  Widget build(BuildContext context) {
    final data = _data;
    return Scaffold(
      appBar: AppBar(title: Text(const ['Dashboard', 'Events', 'Settings'][_tab])),
      body: Column(
        children: [
          if (_error != null)
            MaterialBanner(
              backgroundColor: bad.withValues(alpha: 0.15),
              content: Text(
                data == null || _updated == null ? _error! : '$_error\nShowing data from ${clock(_updated!)}.',
              ),
              actions: [TextButton(onPressed: _load, child: const Text('Retry'))],
            ),
          Expanded(
            child: _tab == 2
                ? _settings()
                : data == null
                ? Center(
                    child: _error == null
                        ? const CircularProgressIndicator()
                        : const Icon(Icons.cloud_off, size: 56, color: muted),
                  )
                : RefreshIndicator(onRefresh: _load, child: _tab == 0 ? _dashboard(data) : _events(data)),
          ),
        ],
      ),
      bottomNavigationBar: NavigationBar(
        selectedIndex: _tab,
        onDestinationSelected: (i) => setState(() => _tab = i),
        destinations: [
          const NavigationDestination(icon: Icon(Icons.dashboard_outlined), label: 'Dashboard'),
          NavigationDestination(
            icon: Badge(
              isLabelVisible: (data?.unacknowledged ?? 0) > 0,
              label: Text('${data?.unacknowledged ?? 0}'),
              child: const Icon(Icons.notifications_outlined),
            ),
            label: 'Events',
          ),
          const NavigationDestination(icon: Icon(Icons.settings_outlined), label: 'Settings'),
        ],
      ),
    );
  }

  Widget _dashboard(Overview data) => ListView(
    padding: const EdgeInsets.all(16),
    children: [
      Row(
        children: [
          Metric('Online', '${data.online}/${data.cameras.where((c) => c.enabled).length}', good),
          const SizedBox(width: 8),
          Metric('Need attention', '${data.attention}', data.attention > 0 ? bad : muted),
          const SizedBox(width: 8),
          Metric('Events 24 h', '${data.events24h}', accent),
        ],
      ),
      const SectionTitle('Cameras'),
      if (data.cameras.isEmpty) const Text('No cameras yet. Add them on the PC.', style: TextStyle(color: muted)),
      // cameras with a problem first
      for (final camera in [...data.cameras]..sort((a, b) => _rank(a).compareTo(_rank(b)))) CameraTile(camera),
      const SectionTitle('Latest events'),
      if (data.events.isEmpty) const Text('No events yet.', style: TextStyle(color: muted)),
      for (final event in data.events.take(5))
        EventTile(widget.api, event, data.cameraName(event.cameraId), () => _open(event)),
    ],
  );

  static int _rank(Camera c) => !c.enabled
      ? 3
      : switch (c.status) {
          'offline' => 0,
          'degraded' => 1,
          _ => 2,
        };

  Widget _events(Overview data) {
    final shown = _onlyNew ? data.events.where((e) => e.isNew).toList() : data.events;
    return ListView(
      padding: const EdgeInsets.all(16),
      children: [
        Wrap(
          spacing: 8,
          children: [
            ChoiceChip(
              label: const Text('All'),
              selected: !_onlyNew,
              onSelected: (_) => setState(() => _onlyNew = false),
            ),
            ChoiceChip(
              label: Text('New (${data.unacknowledged})'),
              selected: _onlyNew,
              onSelected: (_) => setState(() => _onlyNew = true),
            ),
          ],
        ),
        const SizedBox(height: 8),
        if (shown.isEmpty)
          const Padding(
            padding: EdgeInsets.all(32),
            child: Text(
              'Nothing here.',
              textAlign: TextAlign.center,
              style: TextStyle(color: muted),
            ),
          ),
        for (final event in shown) EventTile(widget.api, event, data.cameraName(event.cameraId), () => _open(event)),
      ],
    );
  }

  Widget _settings() {
    final session = widget.api.session;
    return ListView(
      padding: const EdgeInsets.all(16),
      children: [
        Card(
          child: ListTile(
            leading: const Icon(Icons.person_outline),
            title: Text(session.user?.name ?? ''),
            subtitle: Text('${session.user?.username} · ${session.user?.role}'),
          ),
        ),
        const SizedBox(height: 8),
        Card(
          child: ListTile(
            leading: const Icon(Icons.computer),
            title: const Text('PC address'),
            subtitle: Text(
              '${session.address}\n${session.key == null ? 'Typed in by hand' : 'Paired by QR code: a new address is found automatically'}',
            ),
            isThreeLine: true,
          ),
        ),
        if (_updated != null)
          Padding(
            padding: const EdgeInsets.all(8),
            child: Text('Last updated ${clock(_updated!)}', style: const TextStyle(color: muted)),
          ),
        const SizedBox(height: 16),
        OutlinedButton.icon(
          onPressed: () => widget.api.signOut(),
          icon: const Icon(Icons.logout),
          label: const Text('Sign out'),
        ),
        TextButton(onPressed: () => widget.api.unpair(), child: const Text('Disconnect from this PC')),
      ],
    );
  }
}
