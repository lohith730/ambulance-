import 'package:material_ui/material_ui.dart';

import 'api.dart';
import 'app.dart';
import 'auth.dart';

/// Sign-in for each app: phone and SMS code for patients, user name and password for the
/// ambulance crew, and an automatic anonymous identity for drivers.
class SignInScreen extends StatefulWidget {
  const SignInScreen({super.key, required this.role});
  final Role role;
  @override
  State<SignInScreen> createState() => _SignInScreenState();
}

class _SignInScreenState extends State<SignInScreen> {
  final _phone = TextEditingController();
  final _code = TextEditingController();
  final _user = TextEditingController();
  final _password = TextEditingController();
  Map<String, dynamic>? config;
  bool codeSent = false, busy = false;
  String? error, hint;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) => _start());
  }

  @override
  void dispose() {
    for (final c in [_phone, _code, _user, _password]) {
      c.dispose();
    }
    super.dispose();
  }

  Future<void> _start() async {
    final s = AppScope.of(context);
    if (widget.role == Role.driver) {
      await _run(() async => s.signedIn(Session.fromJson(await s.api.post('/api/auth/driver') as Map<String, dynamic>)));
      return;
    }
    try {
      final c = await s.api.get('/api/auth/config') as Map<String, dynamic>;
      if (mounted) setState(() => config = c);
    } catch (e) {
      if (mounted) setState(() => error = '${s.t('offline')}: $e');
    }
  }

  Future<void> _run(Future<void> Function() f) async {
    setState(() {
      busy = true;
      error = null;
    });
    try {
      await f();
    } on ApiException catch (e) {
      if (mounted) setState(() => error = e.message);
    } catch (e) {
      if (mounted) setState(() => error = '${AppScope.of(context).t('offline')}: $e');
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> _sendCode() => _run(() async {
        final s = AppScope.of(context);
        final r = await s.api.post('/api/auth/otp', {'phone': _phone.text}) as Map<String, dynamic>;
        setState(() {
          codeSent = true;
          hint = r['demo_code'] != null ? '${s.t('demoCode')} ${r['demo_code']}' : s.t('codeSent');
        });
      });

  Future<void> _verify() => _run(() async {
        final s = AppScope.of(context);
        final r = await s.api.post('/api/auth/otp/verify', {'phone': _phone.text, 'code': _code.text});
        s.signedIn(Session.fromJson(r as Map<String, dynamic>));
      });

  Future<void> _login() => _run(() async {
        final s = AppScope.of(context);
        final r = await s.api.post('/api/auth/login', {'user': _user.text, 'password': _password.text}) as Map<String, dynamic>;
        if (r['role'] != 'crew') {
          setState(() => error = s.t('crewOnly'));
          return;
        }
        s.signedIn(Session.fromJson(r));
      });

  @override
  Widget build(BuildContext context) {
    final s = AppScope.of(context);
    final demo = config?['demo'] == true;
    final children = <Widget>[];
    if (widget.role == Role.driver) {
      children.add(busy ? const Center(child: CircularProgressIndicator()) : const SizedBox());
      if (error != null) children.add(FilledButton(onPressed: _start, child: Text(s.t('retry'))));
    } else if (widget.role == Role.patient) {
      children.addAll([
        Text(s.t('signInPhone'), style: Theme.of(context).textTheme.titleLarge),
        const SizedBox(height: 12),
        TextField(
          key: const Key('phone'),
          controller: _phone,
          keyboardType: TextInputType.phone,
          autofillHints: const [AutofillHints.telephoneNumber],
          decoration: InputDecoration(labelText: s.t('phone')),
        ),
        const SizedBox(height: 8),
        OutlinedButton(key: const Key('sendCode'), onPressed: busy ? null : _sendCode, child: Text(s.t('sendCode'))),
        if (codeSent) ...[
          const SizedBox(height: 12),
          TextField(
            key: const Key('code'),
            controller: _code,
            keyboardType: TextInputType.number,
            autofillHints: const [AutofillHints.oneTimeCode],
            decoration: InputDecoration(labelText: s.t('code')),
          ),
          const SizedBox(height: 8),
          FilledButton(key: const Key('verify'), onPressed: busy ? null : _verify, child: Text(s.t('signIn'))),
        ],
        if (hint != null) Padding(padding: const EdgeInsets.only(top: 8), child: Text(hint!)),
        if (demo)
          const Padding(
            padding: EdgeInsets.only(top: 16),
            child: Text('Demo profiles: Ravi Kumar 98480 00001 (contact 98480 00002), Fatima Begum 98480 00011.',
                style: TextStyle(color: Colors.black54)),
          ),
        const SizedBox(height: 24),
        // An emergency must never wait for a sign-in.
        FilledButton.icon(
          style: FilledButton.styleFrom(backgroundColor: Colors.red.shade700),
          onPressed: () => openUri(context, 'tel:108'),
          icon: const Icon(Icons.call),
          label: Text(s.t('call108')),
        ),
      ]);
    } else {
      children.addAll([
        Text(s.t('crewSignIn'), style: Theme.of(context).textTheme.titleLarge),
        const SizedBox(height: 12),
        TextField(key: const Key('user'), controller: _user, autofillHints: const [AutofillHints.username],
            decoration: InputDecoration(labelText: s.t('user'))),
        TextField(key: const Key('password'), controller: _password, obscureText: true,
            autofillHints: const [AutofillHints.password], decoration: InputDecoration(labelText: s.t('password')),
            onSubmitted: (_) => _login()),
        const SizedBox(height: 12),
        FilledButton(key: const Key('login'), onPressed: busy ? null : _login, child: Text(s.t('signIn'))),
        if (demo)
          Padding(
            padding: const EdgeInsets.only(top: 16),
            child: Text(
                'Demo (simulated city only): crew-A1 … crew-A4, '
                '${config?['demo_password'] != null ? 'password "${config!['demo_password']}"' : 'ask the organiser for the password'}.',
                style: const TextStyle(color: Colors.black54)),
          ),
      ]);
    }
    if (error != null) {
      children.add(Padding(padding: const EdgeInsets.only(top: 12), child: Text(error!, style: const TextStyle(color: Colors.red))));
    }
    return ListView(padding: const EdgeInsets.all(20), children: children);
  }
}
