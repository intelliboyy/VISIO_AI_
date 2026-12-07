import 'package:flutter/material.dart';

const background = Color(0xFF070B14);
const surface = Color(0xFF101827);
const accent = Color(0xFF38BDF8);
const good = Color(0xFF22C55E);
const warn = Color(0xFFF59E0B);
const bad = Color(0xFFEF4444);
const muted = Color(0xFF8FA2BC);

Color statusColor(String status) => switch (status) {
  'online' => good,
  'degraded' => warn,
  'connecting' => accent,
  _ => bad,
};

Color severityColor(String severity) => switch (severity) {
  'critical' => const Color(0xFFFB7185),
  'high' => bad,
  'medium' => warn,
  'low' => accent,
  _ => muted,
};

ThemeData appTheme() {
  final scheme = ColorScheme.fromSeed(seedColor: accent, brightness: Brightness.dark).copyWith(surface: background);
  return ThemeData(
    colorScheme: scheme,
    scaffoldBackgroundColor: background,
    appBarTheme: const AppBarTheme(backgroundColor: background, surfaceTintColor: Colors.transparent),
    cardTheme: const CardThemeData(color: surface, margin: EdgeInsets.zero),
    navigationBarTheme: const NavigationBarThemeData(backgroundColor: surface),
    inputDecorationTheme: const InputDecorationTheme(border: OutlineInputBorder()),
    useMaterial3: true,
  );
}
