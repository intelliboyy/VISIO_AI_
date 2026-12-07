class User {
  User({required this.username, required this.name, required this.role});
  final String username, name, role;
  bool get canAcknowledge => role == 'operator' || role == 'admin';
  factory User.fromJson(Map<String, dynamic> j) => User(
    username: j['username'] as String? ?? '',
    name: j['name'] as String? ?? '',
    role: j['role'] as String? ?? 'viewer',
  );
  Map<String, dynamic> toJson() => {'username': username, 'name': name, 'role': role};
}

class Camera {
  Camera({
    required this.id,
    required this.name,
    required this.area,
    required this.enabled,
    required this.status,
    this.reason,
    this.lastSeen,
  });
  final String id, name, area, status;
  final bool enabled;
  final String? reason, lastSeen;
  factory Camera.fromJson(Map<String, dynamic> j) => Camera(
    id: j['id'] as String,
    name: j['name'] as String? ?? j['id'] as String,
    area: j['area'] as String? ?? '',
    enabled: j['enabled'] as bool? ?? true,
    status: j['status'] as String? ?? 'offline',
    reason: j['status_reason'] as String?,
    lastSeen: j['last_seen'] as String?,
  );
}

class VmsEvent {
  VmsEvent({
    required this.id,
    required this.cameraId,
    required this.type,
    required this.severity,
    required this.status,
    required this.ts,
    required this.localTime,
    this.snapshotUrl,
    this.note,
    this.zone,
  });
  final String id, cameraId, type, severity, status, ts, localTime;
  final String? snapshotUrl, note, zone;

  /// 'restricted_zone_intrusion' → 'Restricted zone intrusion'
  String get title {
    if (type == 'camera_online') return 'Camera back online';
    final words = type.replaceAll('_', ' ');
    return words.isEmpty ? 'Event' : words[0].toUpperCase() + words.substring(1);
  }

  bool get isNew => status == 'new';

  factory VmsEvent.fromJson(Map<String, dynamic> j) {
    final local = [j['local_date'], j['local_time']].whereType<String>().join(' ');
    final payload = j['payload'];
    return VmsEvent(
      id: j['id'] as String,
      cameraId: j['camera_id'] as String? ?? '',
      type: j['type'] as String? ?? '',
      severity: j['severity'] as String? ?? 'medium',
      status: j['status'] as String? ?? 'new',
      ts: j['ts'] as String? ?? '',
      localTime: local.isEmpty ? (j['ts'] as String? ?? '') : local,
      snapshotUrl: j['snapshot_url'] as String?,
      note: j['note'] as String?,
      zone: payload is Map ? payload['zone_name'] as String? : null,
    );
  }
}

class Overview {
  Overview({required this.cameras, required this.events, required this.events24h});
  final List<Camera> cameras;
  final List<VmsEvent> events;
  final int events24h;

  int get online => cameras.where((c) => c.enabled && c.status == 'online').length;
  int get attention => cameras.where((c) => c.enabled && (c.status == 'offline' || c.status == 'degraded')).length;
  int get unacknowledged => events.where((e) => e.isNew).length;
  String cameraName(String id) => cameras.where((c) => c.id == id).map((c) => c.name).firstOrNull ?? id;
}
