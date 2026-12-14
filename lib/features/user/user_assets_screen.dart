import 'package:flutter/material.dart';

import '../assets/assets_screen.dart';
import '../dashboard/dashboard_controller.dart';

class UserAssetsScreen extends StatelessWidget {
  const UserAssetsScreen(
      {super.key, required this.controller, this.active = true});

  final DashboardController controller;
  final bool active;

  @override
  Widget build(BuildContext context) =>
      AssetsScreen(controller: controller, userScoped: true, active: active);
}
