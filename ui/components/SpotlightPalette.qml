import QtQuick
import qs.Commons
import qs.Commons as Commons
import "../../lib/ThemeColors.js" as ThemeColors
import "ThemeTokens.js" as ThemeTokens

// Spotlight's surfaces paint on its glass card rather than the shell kit, so
// every colour they derive from the theme is computed once here.
QtObject {
  id: pal

  property color foreground: Commons.Color.foreground
  property color accent: Commons.Color.accent
  property string fontFamily: Style.font.family
  property int hairline: 1
  property int rowRadius: 8

  // Colours only the theme file names: Commons.Color has no green.
  property var named: ({})
  readonly property var theme: Object.assign({}, pal.named, {
    foreground: pal.foreground, background: Commons.Color.menu.background, accent: pal.accent,
    selectedText: Commons.Color.menu.selectedText,
    warning: Commons.Color.warning, urgent: Commons.Color.urgent
  })
  readonly property var tokens: ThemeTokens.tokens(pal.theme)

  // Opaque, so text keeps its contrast whatever shows through the glass.
  readonly property color background: pal.tokens.background
  readonly property color surface: pal.tokens.surface
  // Colours to write with: each reads on every surface and wash here.
  readonly property color secondary: pal.tokens.secondary
  readonly property color dim: pal.tokens.dim
  readonly property color accentInk: pal.tokens.accentInk
  readonly property color selectedText: pal.tokens.selectedText
  readonly property color success: pal.tokens.success
  readonly property color warning: pal.tokens.warning
  readonly property color error: pal.tokens.error

  readonly property color line: Util.alpha(pal.foreground, 0.1)
  readonly property color lineHot: Util.alpha(pal.foreground, 0.22)
  readonly property color lineFocus: Util.alpha(pal.accent, 0.7)
  readonly property color fill: Util.alpha(pal.foreground, ThemeColors.WASH.fill)
  readonly property color fillHot: Util.alpha(pal.foreground, ThemeColors.WASH.fillHot)
  readonly property color selectedFill: Util.alpha(pal.foreground, ThemeColors.WASH.selected)
  readonly property color armedFill: Util.alpha(pal.error, ThemeColors.WASH.armed)
  readonly property color accentFill: pal.wash(pal.accent)
  readonly property color glow: Util.alpha(pal.accent, ThemeColors.WASH.glow)
  // Not "onAccent": QML reads that as a signal handler and leaves it black.
  readonly property color accentLabel: pal.background
  readonly property Gradient cardGradient: Gradient {
    GradientStop { position: 0; color: pal.tokens.surfaceTop }
    GradientStop { position: 1; color: pal.surface }
  }

  function wash(color) { return Util.alpha(color, ThemeColors.WASH.tint) }
}
