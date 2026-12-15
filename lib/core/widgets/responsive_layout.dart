import 'package:flutter/material.dart';

enum ViewportSize {
  mobile,
  tablet,
  desktop,
  wideDesktop;

  static ViewportSize fromWidth(double width) => switch (width) {
        < 600 => mobile,
        < 1024 => tablet,
        < 1440 => desktop,
        _ => wideDesktop,
      };

  bool get isDesktop => this == desktop || this == wideDesktop;
  double get dashboardMaxWidth => this == wideDesktop ? 1600 : 1280;
}

/// Supplies the shell viewport to pages whose constraints exclude navigation.
class ResponsiveViewport extends InheritedWidget {
  const ResponsiveViewport(
      {super.key, required this.size, required super.child});

  final ViewportSize size;

  static bool hasDesktopShell(BuildContext context) =>
      context
          .dependOnInheritedWidgetOfExactType<ResponsiveViewport>()
          ?.size
          .isDesktop ??
      false;

  static ViewportSize of(BuildContext context, BoxConstraints constraints) =>
      context.dependOnInheritedWidgetOfExactType<ResponsiveViewport>()?.size ??
      ViewportSize.fromWidth(constraints.maxWidth);

  @override
  bool updateShouldNotify(ResponsiveViewport oldWidget) =>
      size != oldWidget.size;
}

/// Keeps the same children mounted while changing their available widths.
class ResponsiveColumns extends StatelessWidget {
  const ResponsiveColumns({
    super.key,
    required this.columns,
    required this.children,
    this.spacing = 12,
  });

  final int columns;
  final List<Widget> children;
  final double spacing;

  @override
  Widget build(BuildContext context) => LayoutBuilder(
        builder: (context, constraints) {
          final width =
              (constraints.maxWidth - spacing * (columns - 1)) / columns;
          return Wrap(
            spacing: spacing,
            runSpacing: spacing,
            children: [
              for (final child in children)
                SizedBox(width: width, child: child),
            ],
          );
        },
      );
}
