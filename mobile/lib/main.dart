import 'package:material_ui/material_ui.dart';

import 'src/app.dart';
import 'src/settings.dart';

/// One app with a role picker. For separate store apps build with
/// --target lib/main_patient.dart, lib/main_crew.dart or lib/main_driver.dart.
Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  runApp(SmartAmbulanceApp(settings: await Settings.load()));
}
