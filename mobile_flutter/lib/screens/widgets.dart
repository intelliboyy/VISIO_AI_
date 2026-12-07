import 'dart:typed_data';

import 'package:flutter/material.dart';

import '../api.dart';
import '../models.dart';
import '../theme.dart';

String clock(DateTime t) => '${t.hour.toString().padLeft(2, '0')}:${t.minute.toString().padLeft(2, '0')}';

class Metric extends StatelessWidget {
  const Metric(this.label, this.value, this.color, {super.key});
  final String label, value;
  final Color color;
  @override
  Widget build(BuildContext context) => Expanded(
    child: Card(
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            FittedBox(
              child: Text(
                value,
                style: TextStyle(fontSize: 26, fontWeight: FontWeight.w800, color: color),
              ),
            ),
            const SizedBox(height: 4),
            Text(label, maxLines: 2, style: const TextStyle(fontSize: 11, color: muted)),
          ],
        ),
      ),
    ),
  );
}

class SectionTitle extends StatelessWidget {
  const SectionTitle(this.text, {super.key});
  final String text;
  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.only(top: 20, bottom: 8),
    child: Text(text, style: Theme.of(context).textTheme.titleMedium),
  );
}

class CameraTile extends StatelessWidget {
  const CameraTile(this.camera, {super.key});
  final Camera camera;
  @override
  Widget build(BuildContext context) {
    final status = camera.enabled ? camera.status : 'disabled';
    final color = camera.enabled ? statusColor(camera.status) : muted;
    final detail = [
      camera.area,
      if (camera.enabled && camera.status != 'online') camera.reason,
    ].whereType<String>().where((s) => s.isNotEmpty);
    return Card(
      child: ListTile(
        leading: Icon(camera.enabled && camera.status == 'offline' ? Icons.videocam_off : Icons.videocam, color: color),
        title: Text(camera.name),
        subtitle: detail.isEmpty ? null : Text(detail.join(' · ')),
        trailing: Text(
          status,
          style: TextStyle(color: color, fontWeight: FontWeight.w600),
        ),
      ),
    );
  }
}

class Picture extends StatefulWidget {
  const Picture(this.api, this.path, {super.key, this.fit = BoxFit.cover});
  final Api api;
  final String? path;
  final BoxFit fit;
  @override
  State<Picture> createState() => _PictureState();
}

class _PictureState extends State<Picture> {
  late Future<Uint8List>? _bytes = _fetch();
  Future<Uint8List>? _fetch() => widget.path == null ? null : widget.api.picture(widget.path!);

  @override
  void didUpdateWidget(Picture old) {
    super.didUpdateWidget(old);
    if (old.path != widget.path) _bytes = _fetch();
  }

  @override
  Widget build(BuildContext context) {
    const empty = ColoredBox(
      color: Colors.black26,
      child: Center(child: Icon(Icons.image_outlined, color: muted)),
    );
    if (_bytes == null) return empty;
    return FutureBuilder<Uint8List>(
      future: _bytes,
      builder: (context, snapshot) => snapshot.hasData
          ? Image.memory(snapshot.data!, fit: widget.fit, gaplessPlayback: true, errorBuilder: (_, _, _) => empty)
          : empty,
    );
  }
}

class EventTile extends StatelessWidget {
  const EventTile(this.api, this.event, this.camera, this.onTap, {super.key});
  final Api api;
  final VmsEvent event;
  final String camera;
  final VoidCallback onTap;
  @override
  Widget build(BuildContext context) => Card(
    child: ListTile(
      onTap: onTap,
      leading: ClipRRect(
        borderRadius: BorderRadius.circular(6),
        child: SizedBox(width: 64, height: 48, child: Picture(api, event.snapshotUrl)),
      ),
      title: Text(event.title, style: TextStyle(fontWeight: event.isNew ? FontWeight.w700 : FontWeight.w400)),
      subtitle: Text('$camera\n${event.localTime}'),
      isThreeLine: true,
      trailing: Icon(
        event.isNew ? Icons.circle : Icons.check,
        size: event.isNew ? 12 : 18,
        color: severityColor(event.severity),
      ),
    ),
  );
}

Future<void> showEvent(BuildContext context, Api api, VmsEvent event, String camera) => Navigator.of(context).push(
  MaterialPageRoute<void>(
    builder: (_) => EventScreen(api: api, event: event, camera: camera),
  ),
);

class EventScreen extends StatefulWidget {
  const EventScreen({super.key, required this.api, required this.event, required this.camera});
  final Api api;
  final VmsEvent event;
  final String camera;
  @override
  State<EventScreen> createState() => _EventScreenState();
}

class _EventScreenState extends State<EventScreen> {
  late VmsEvent _event = widget.event;
  bool _busy = false;

  Future<void> _acknowledge() async {
    setState(() => _busy = true);
    try {
      final updated = await widget.api.acknowledge(_event.id);
      if (mounted) setState(() => _event = updated);
    } on SignedOutException {
      // the app switches to the sign-in screen
    } on ApiException catch (e) {
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(e.message)));
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final rows = {
      'Camera': widget.camera,
      'Time': _event.localTime,
      'Severity': _event.severity,
      'Status': _event.status.replaceAll('_', ' '),
      if (_event.zone != null) 'Zone': _event.zone!,
      if (_event.note != null) 'Note': _event.note!,
      'Event': _event.id,
    };
    return Scaffold(
      appBar: AppBar(title: Text(_event.title)),
      body: SafeArea(
        child: ListView(
          padding: const EdgeInsets.all(16),
          children: [
            AspectRatio(
              aspectRatio: 16 / 9,
              child: InteractiveViewer(
                maxScale: 5,
                child: Picture(widget.api, _event.snapshotUrl, fit: BoxFit.contain),
              ),
            ),
            const SizedBox(height: 16),
            for (final row in rows.entries)
              Padding(
                padding: const EdgeInsets.symmetric(vertical: 6),
                child: Row(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    SizedBox(
                      width: 90,
                      child: Text(row.key, style: const TextStyle(color: muted)),
                    ),
                    Expanded(child: Text(row.value)),
                  ],
                ),
              ),
            const SizedBox(height: 16),
            if (_event.isNew && (widget.api.session.user?.canAcknowledge ?? false))
              FilledButton.icon(
                onPressed: _busy ? null : _acknowledge,
                icon: const Icon(Icons.done_all),
                label: Text(_busy ? 'Saving…' : 'Acknowledge'),
              ),
          ],
        ),
      ),
    );
  }
}
