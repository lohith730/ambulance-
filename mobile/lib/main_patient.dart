import 'package:material_ui/material_ui.dart';

import 'src/app.dart';
import 'src/settings.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  runApp(SmartAmbulanceApp(settings: await Settings.load(), role: Role.patient));
}
