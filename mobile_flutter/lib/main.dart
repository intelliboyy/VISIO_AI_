import 'package:flutter/material.dart';

import 'api.dart';
import 'screens/home.dart';
import 'screens/login.dart';
import 'screens/pair.dart';
import 'store.dart';
import 'theme.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  final store = SecureSessionStore();
  final api = Api(await store.load(), store);
  runApp(VisioApp(api: api));
}

class VisioApp extends StatefulWidget {
  const VisioApp({super.key, required this.api});
  final Api api;
  @override
  State<VisioApp> createState() => _VisioAppState();
}

class _VisioAppState extends State<VisioApp> {
  final _navigator = GlobalKey<NavigatorState>();
  late bool _signedIn = widget.api.session.signedIn;

  @override
  void initState() {
    super.initState();
    widget.api.addListener(_onSession);
    widget.api.findAgain(); // the PC may have restarted since the app was last open
  }

  @override
  void dispose() {
    widget.api.removeListener(_onSession);
    super.dispose();
  }

  void _onSession() {
    final signedIn = widget.api.session.signedIn;
    // signing out (by choice or because the session ended) closes whatever was open on top
    if (_signedIn && !signedIn) _navigator.currentState?.popUntil((route) => route.isFirst);
    _signedIn = signedIn;
    setState(() {});
  }

  @override
  Widget build(BuildContext context) {
    final api = widget.api;
    return MaterialApp(
      title: 'Visio-IT VMS',
      debugShowCheckedModeBanner: false,
      navigatorKey: _navigator,
      theme: appTheme(),
      home: api.session.signedIn
          ? HomeScreen(api: api)
          : api.session.address != null
          ? LoginScreen(api: api)
          : PairScreen(api: api),
    );
  }
}
