import QtQuick
import Quickshell
import Quickshell.Hyprland
import Quickshell.Io
import Quickshell.Wayland
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "ui/components"
import "ui/panels"
import "lib/Calc.js" as Calc
import "lib/Units.js" as Units
import "lib/Currency.js" as Currency
import "lib/NaturalTime.js" as NaturalTime
import "lib/Web.js" as Web
import "lib/Fuzzy.js" as Fuzzy
import "lib/Frecency.js" as Frecency
import "lib/Commands.js" as Commands
import "lib/Menu.js" as Menu
import "lib/Apps.js" as Apps
import "lib/FileRank.js" as FileRank
import "lib/Query.js" as Query
import "lib/Views.js" as Views
import "lib/Preview.js" as Preview
import "lib/Ranking.js" as Ranking
import "lib/Chord.js" as Chord
import "lib/SettingsQueue.js" as SettingsQueue
import "lib/WeatherIntent.js" as WeatherIntent
import "lib/AiOptions.js" as AiOptions

// Rows are plain data carrying a `kind`; activate() is the only place that
// turns a kind into an effect. Nothing from the query is ever evaluated: the
// calculator has its own parser and every command runs through an argv vector.
Item {
  id: root

  property string omarchyPath: Quickshell.env("OMARCHY_PATH")
  property var shell: null
  onShellChanged: {
    root.refreshHides()
    root.refreshMenuCommands()
    root.refreshPluginCommands()
  }
  property var manifest: null

  readonly property string pluginId: (manifest && manifest.id) || "majix.spotlight"
  // Omarchy 4.0.3 gates the shell's application library behind a manifest
  // kind of "menu" — which this manifest now declares — but the manifest that
  // gate reads has been through an Instantiator model by the time it arrives,
  // and a QVariantMap round trip leaves `kinds` an array that no longer
  // answers to Array.isArray. The check inside manifestHasKind() therefore
  // cannot pass for any third-party plugin, whatever it declares. Applications
  // come from DesktopEntries instead while that holds; the moment the host
  // starts handing the library over again, every path below switches back to
  // it on its own.
  readonly property var appLibrary: root.shell ? root.shell.appLibrary : null
  readonly property string home: Quickshell.env("HOME")
  readonly property string pluginFolder: decodeURIComponent(
    String(Qt.resolvedUrl(".")).replace(/^file:\/\//, "").replace(/\/$/, ""))

  // Spotlight is `keepLoaded`, so it lives inside the long-running
  // omarchy-shell process rather than being torn down with the overlay.
  // Nothing it reads may therefore be open-ended: a file, a process output or
  // a network response that is unbounded at the point of reading stays
  // resident for the life of the session. Every one of those crossings goes
  // through bin/spotlight-helper, which caps the bytes, imposes its own
  // wall-clock deadline with a process-group teardown, and hands back a
  // normalised, count-limited projection. No FileView, no raw subprocess.
  readonly property string helper: decodeURIComponent(
    String(Qt.resolvedUrl("bin/spotlight-helper")).replace(/^file:\/\//, ""))

  function helperArgv(args) {
    return ["python3", root.helper].concat(args)
  }

  function startHelper(proc, args) {
    proc.run(root.helperArgv(["--stdin-args", args[0]]), args.slice(1))
  }

  function startWithStdin(component, text) {
    var proc = component.createObject(root)
    if (!proc) return
    proc.stdinEnabled = true
    proc.running = true
    proc.write(String(text))
    proc.stdinEnabled = false
  }

  function copyText(text) {
    root.startWithStdin(copyProcessComponent, text)
  }

  Component {
    id: copyProcessComponent
    Process {
      id: copyRun
      command: root.helperArgv(["copy-text"])
      onExited: Qt.callLater(function() { copyRun.destroy() })
    }
  }

  // The terminal keeps its argv for its lifetime, so the command reaches
  // spotlight-prefill.bash through a private file the helper writes.
  function openPrefilledTerminal(text) {
    root.startWithStdin(prefillProcessComponent, text)
  }

  Component {
    id: prefillProcessComponent
    Process {
      id: prefillRun
      command: root.helperArgv(["write-prefill"])
      stdout: StdioCollector {
        waitForEnd: true
        onStreamFinished: {
          var reply = root.helperReply(text)
          if (reply && typeof reply.path === "string")
            Util.execArgv(["omarchy-launch-terminal", "bash", "--rcfile",
              root.pluginFolder + "/bin/spotlight-prefill.bash", "-s", "--", reply.path])
          Qt.callLater(function() { prefillRun.destroy() })
        }
      }
    }
  }

  // A refusal is not an error path here — the caller keeps its defaults, which
  // is what failing closed looks like for a launcher.
  function helperReply(raw) {
    try {
      var text = String(raw || "")
      if (text.length > root.maxHelperPayloadChars) return null
      var parsed = JSON.parse(text)
      if (parsed && typeof parsed === "object" && parsed.ok === true) return parsed
    } catch (e) {
    }
    return null
  }

  function helperError(raw) {
    try {
      var text = String(raw || "")
      if (text.length > root.maxHelperPayloadChars) return ""
      var parsed = JSON.parse(text)
      if (parsed && typeof parsed.error === "string") return parsed.error.slice(0, 120)
    } catch (e) {
    }
    return ""
  }

  property bool opened: false
  property real presentationProgress: opened ? 1 : 0
  onPresentationProgressChanged: if (presentationProgress === 0 && !opened) root.finishClose()
  Behavior on presentationProgress {
    id: presentationMotion
    NumberAnimation {
      duration: root.settings.reduceMotion ? 0 : (presentationMotion.targetValue === 1 ? 220 : 140)
      easing.type: presentationMotion.targetValue === 1 ? Easing.OutCubic : Easing.InCubic
    }
  }
  property string query: ""
  property int selectedIndex: 0
  // The right pane only browses the row selected on the left. Once that row
  // changes (hover, a click, an async rebuild) the listing belongs to nothing
  // on screen, so browsing ends with it.
  onSelectedIndexChanged: {
    if (root.folderProcess) root.folderProcess.running = false
    root.folderProcess = null
    if (root.folderPath) {
      root.folderStack = []
      root.folderRows = []
      root.folderPath = ""
    }
    root.schedulePreview()
  }
  property bool cursorActive: true
  property bool navigatingResults: false
  property var folderStack: []
  property var folderRows: []
  property string folderPath: ""
  property int folderIndex: 0
  property var folderProcess: null

  function resetFolders() {
    if (root.folderProcess) root.folderProcess.running = false
    root.folderProcess = null
    root.folderStack = []
    root.folderRows = []
    root.folderPath = ""
    root.navigatingResults = false
  }

  function enterFolder() {
    if (!root.previewShown) return false
    var r = root.folderPath ? root.folderRows[root.folderIndex] : root.selectedRow()
    if (!r || r.kind !== "file" || r.accessory !== "Folder") return false
    if (root.folderProcess) root.folderProcess.running = false
    var proc = folderProcessComponent.createObject(root, { path: r.payload.path })
    root.folderProcess = proc
    root.startHelper(proc, ["browse-directory", r.payload.path])
    return true
  }

  function loadFolder(raw, proc) {
    if (root.folderProcess !== proc || !root.opened) return
    root.folderProcess = null
    var reply = root.helperReply(raw)
    var next = []
    if (reply && reply.kind === "dir") {
      var entries = reply.entries || []
      for (var i = 0; i < entries.length; i++) {
        var e = entries[i]
        next.push(root.row({ key: "file:" + e.path, kind: "file", title: e.name,
          subtitle: proc.path, section: proc.path, resultType: "file",
          accessory: e.isDir ? "Folder" : "File", icon: e.isDir ? "󰉋" : "󰈔",
          primaryLabel: "Open", secondaryLabel: e.isDir ? "Open parent folder" : "Show in folder",
          payload: { path: e.path, dir: proc.path } }))
      }
      if (reply.more) next.push(root.row({ kind: "noop", title: "Showing the first " + entries.length + " entries", section: proc.path }))
    }
    if (!next.length) next.push(root.row({ kind: "noop", section: proc.path,
      title: !reply ? "Folder unavailable" : reply.kind === "hidden" ? "Contents hidden for private files"
        : reply.kind === "dir" ? "Empty folder" : "Not a folder" }))
    root.folderStack = root.folderStack.concat([{ path: root.folderPath, rows: root.folderRows,
      index: root.folderIndex }])
    root.folderPath = proc.path
    root.folderRows = next
    root.folderIndex = 0
  }

  function leaveFolder() {
    if (root.folderProcess) root.folderProcess.running = false
    root.folderProcess = null
    if (!root.folderStack.length) return false
    var stack = root.folderStack.slice()
    var previous = stack.pop()
    root.folderStack = stack
    root.folderPath = previous.path
    root.folderRows = previous.rows
    root.folderIndex = previous.index
    return true
  }

  Component {
    id: folderProcessComponent
    HelperProcess {
      id: folderRun
      required property string path
      property bool delivered: false
      stdout: StdioCollector {
        waitForEnd: true
        onStreamFinished: {
          folderRun.delivered = true
          root.loadFolder(text, folderRun)
        }
      }
      onExited: Qt.callLater(function() {
        if (!folderRun.delivered) root.loadFolder("", folderRun)
        folderRun.destroy()
      })
    }
  }

  // displayModel mirrors only the display fields; the payload stays here and is
  // read back by index, so ListModel never has to hold a nested object.
  property var rows: []
  property bool aiActive: false
  property bool aiBusy: false
  property string aiError: ""
  property string aiProgress: ""
  property var aiResult: null
  property string aiQuery: ""
  property real aiReadPosition: 0
  property int aiGeneration: 0
  property var aiProcess: null

  // Each async cache has its own Process and rebuilds when it lands, so a slow
  // provider never blocks the fast ones.
  property var suggestionRows: []
  property string suggestionFor: ""
  property var fileRows: []
  property string fileFor: ""
  property var reminderRows: []
  property var clipboardRows: []
  property string clipboardFor: ""
  property var tldrPage: null
  property var viewRows: []
  property string viewState: "idle"
  property string viewName: ""
  property int viewGeneration: 0
  property var viewProcess: null
  property bool viewPartial: false
  property var currencySession: Currency.createSession()
  property var currencyProcess: null
  property var pendingCurrency: null

  // Destructive commands need a second Enter.
  property string armedKey: ""

  // The row the user deliberately put the cursor on — arrow keys, or a pointer
  // that actually moved. Empty means "whatever is top right now", and that is
  // the rule that makes Enter safe while async rows are still landing: a late
  // rebuild can reshuffle the list without the cursor ever drifting off the
  // best answer onto a web suggestion.
  property string pinnedKey: ""

  // AppLibrary applies Omarchy's launcher hide list itself, so this copy is
  // read only when the DesktopEntries fallback builds the list.
  property var appHides: Apps.hiddenMap([])

  // The visible Omarchy menu as the helper last read it. `menu:` browses the
  // items; menuCommands is the same tree for ordinary search.
  property var menuItems: []
  property var menuCommands: []
  property var curatedCommands: Commands.commands()
  property string menuReply: ""
  property bool menuFailed: false
  // Opened on the menu by a shortcut, where Esc closes as in the real one.
  property bool openedInMenu: false

  property var pluginCommands: []

  // An id the probe could not answer is absent rather than false, and an
  // absent id draws no switch: a missing state is unknown, and a switch that
  // is confidently wrong is worse than no switch at all.
  property var toggleStates: ({})

  // The helper validates and bounds the store before it reaches this
  // long-lived process.
  property var usage: Frecency.emptyStore()

  // Hard ceilings on everything the model will hold, applied where the rows
  // are built rather than after. maxApps is a user setting, so it is clamped
  // rather than trusted; the rest bound lists that arrive from outside.
  readonly property int maxAppRows: 24
  // The helper returns at most 400 hits; the shared global cap shows at most
  // 50 after ranking.
  readonly property int maxFileRows: 50
  readonly property int maxUnifiedFileRows: 4
  // Install and Remove name most apps there are. In a mixed list they must
  // leave room for files, windows and the web; `menu:` shows all of them.
  readonly property int maxPackageRows: 6
  // Must match bin/spotlight-helper's file-search limits: the helper first
  // truncates the pattern to 256 characters, then AND-filters on its first
  // 8 terms. FileRank must score that same bounded pattern; otherwise text
  // fd never required can either collapse candidates to the residual tier
  // or favor an incidental match.
  readonly property int filePatternChars: 256
  readonly property int fileMaxTerms: 8
  readonly property int maxClipboardRows: 50
  readonly property int maxReminderRows: 50
  // The helper returns at most 200 entries; lib/Views.js adds at most one
  // extra row (direct connect, manage, or a note).
  readonly property int maxViewEntries: 200
  readonly property int maxQueryChars: 512
  readonly property int maxPayloadChars: 4096
  readonly property int maxHelperPayloadChars: 524288
  readonly property int maxAppCandidates: 512
  readonly property int maxWindowCandidates: 256
  readonly property int maxGlobalResults: 50

  // The empty query is a digest, not a search: every source is capped on its
  // own so the longest one cannot crowd the others off the list. Ranking.rank
  // already orders the sections by result type.
  readonly property int idleAppRows: 5
  readonly property int idleWindowRows: 2
  readonly property int idleCommandRows: 1
  readonly property int idleFileRows: 2
  readonly property int maxTitleChars: 512
  readonly property int maxSubtitleChars: 1024

  property var settings: ({
    webSuggestions: false,
    currencyRates: true,
    searchEngine: "g",
    defaultCurrency: "",
    fileSearch: true,
    fileSearchAlways: true,
    clipboardSearch: true,
    clipboardSearchAlways: true,
    previewPane: true,
    reduceMotion: false,
    learningEnabled: true,
    aiEnabled: false,
    aiProvider: "claude",
    aiModel: "",
    aiEffort: "",
    aiWebSearch: false,
    artifactSettings: ({ weather: { defaultLocation: "" } }),
    maxResults: 20,
    maxApps: 8,
    maxSuggestions: 4,
    verticalPosition: 50,
    horizontalPosition: 50,
    cardOpacity: 0.60,
    // true until the helper answers, so the tour never flashes before the
    // first-run flag has actually been read.
    setupCompleted: true
  })

  // Spotlight.qml does all of the tour's I/O; SetupTour.qml only paints.
  property bool tourActive: false
  property string bindingState: ""
  property var tourBinding: ({ current: "", previous: "", managed: false,
                              bound: {}, unknownMods: [] })
  // Written on first run so a fresh install has a working shortcut before the
  // tour is ever opened. The tour can still change it.
  readonly property string defaultChord: "ALT + SPACE"
  property bool autoBindDone: false
  property bool tourFromSettings: false

  // The panel paints settings; this file writes them.
  property bool settingsActive: false
  property var aiModels: ({ claude: [], codex: [], opencode: [] })
  property bool aiModelsLoading: false
  property var settingsWrites: SettingsQueue.create()
  // Set by a saved write: a read started before it must not undo it.
  property bool settingsReadStale: false
  readonly property bool settingsSaveFailed: settingsWrites.failed
  property string settingsSaveError: ""
  property bool editAfterSave: false

  // Shares the [menu] surface tokens, so any theme that styles the Omarchy
  // menu styles this too.
  readonly property color foreground: Commons.Color.menu.text
  readonly property color accent: Commons.Color.accent
  readonly property SpotlightPalette chrome: SpotlightPalette {
    foreground: root.foreground
    accent: root.accent
  }
  // Use the settings draft so the card previews changes during a queued write.
  readonly property color glassBackground: Util.alpha(Commons.Color.menu.background, settingsPanel.draft.cardOpacity)
  readonly property color glassBorder: Util.alpha(Commons.Color.foreground, 0.09)
  readonly property color glassSheen: Util.alpha(Commons.Color.foreground, 0.07)
  readonly property color scrim: Util.alpha(Commons.Color.menu.scrim, 0.25)
  readonly property color selectedBackground: root.chrome.selectedFill
  readonly property color selectedText: root.chrome.selectedText
  readonly property color dividerColor: Util.alpha(Commons.Color.foreground, 0.06)
  readonly property string fontFamily: Style.font.menuFamily

  // The search glyph and every row icon align to one left rail at `gutter`; a
  // row is inset by `listPadding` and carries the remainder internally, so the
  // rail survives the inset.
  readonly property int gutter: Style.space(21)
  readonly property int listPadding: Style.space(10)
  readonly property int rowInset: gutter - listPadding

  readonly property int cardRadius: Style.space(12)
  readonly property int rowRadius: Style.space(8)
  readonly property int searchHeight: Style.space(56)
  readonly property int rowHeight: Style.space(36)
  readonly property int sectionHeight: Style.space(24)
  readonly property int footerHeight: Style.space(36)
  // Sized so the full empty-query digest lands above the fold: 5 apps, 1
  // command, 2 files and 2 windows at rowHeight, plus their four section
  // headings at sectionHeight. A query may still scroll.
  readonly property int maxListHeight: Style.space(456)
  readonly property int hairline: Style.spacing.hairline

  // Between heading (16) and display (24): a hero input that is still an
  // input. Scales with the user's font size rather than being pinned to 18px.
  readonly property int searchFontSize: Math.round(Style.font.baseSize * 1.5)

  // Reserve the fully expanded height so results never move the search field.
  readonly property int maxCardHeight: searchHeight + hairline
    + listPadding * 2 + maxListHeight + hairline + footerHeight

  // The payload may carry {"query": "..."} so a keybind can summon Spotlight
  // already primed, e.g. bound to open straight into "remind me ".
  function open(payloadJson) {
    if (!root.opened) root.finishClose()
    root.resetFolders()
    var initial = ""
    try {
      var rawPayload = String(payloadJson || "{}")
      if (rawPayload.length > root.maxPayloadChars) rawPayload = "{}"
      var payload = JSON.parse(rawPayload)
      if (payload && typeof payload.query === "string")
        initial = payload.query.slice(0, root.maxQueryChars)
    } catch (e) {
      initial = ""
    }
    var resumeAi = (!initial || initial === root.aiQuery) && root.aiQuery !== ""
      && (root.aiBusy || root.aiResult !== null || root.aiError !== "")

    root.opened = true
    root.tourActive = false
    root.settingsActive = false
    root.tourFromSettings = false
    root.armedKey = ""
    root.pendingCurrency = null
    root.rows = []
    root.aiActive = false
    root.pinnedKey = ""
    root.refreshPluginCommands()
    // A re-summon reloads the view instead of reusing the last list.
    root.resetView("")
    root.openedInMenu = !resumeAi && Query.parse(initial).filter === "menu"
    input.text = resumeAi ? root.aiQuery : initial
    input.cursorPosition = input.text.length
    root.selectedIndex = 0
    root.cursorActive = true
    root.suggestionRows = []
    root.suggestionFor = ""
    root.fileRows = []
    root.fileFor = ""
    root.clipboardRows = []
    root.clipboardFor = ""
    root.tldrPage = null
    root.fileReveal = null
    // The panel appears under wherever the pointer already is. Hold the cursor
    // for the same beat a keystroke would, so opening over a row does not hand
    // it the selection before the first character is typed.
    typingGuard.restart()
    if (root.appLibrary) root.appLibrary.refreshIcons()
    // Settings are re-read on every open rather than watched. A watcher on a
    // predictable path is a standing invitation to whatever can write it; one
    // bounded read when the user asks for the launcher costs nothing and picks
    // up an edit just as promptly.
    root.refreshSettings()
    root.refreshReminders()
    root.refreshToggleStates()
    root.refreshMenuCommands()
    root.syncView(Query.parse(root.query).filter)
    root.updateCurrency()
    root.rebuild()
    if (resumeAi) {
      aiPanel.restoringScroll = true
      root.aiActive = true
      aiPanel.restoreScroll(root.aiReadPosition)
    }
    pointerGate.reset()
    if (root.setupPending() || (tour.started && !tour.singleStep)) root.resumeTour()
    Qt.callLater(function() {
      if (!root.opened) return
      if (root.tourActive) tour.focusStep()
      else input.forceActiveFocus()
      resultList.positionViewAtBeginning()
    })
  }

  function close() {
    // dismiss() closes before asking the shell to hide, and the shell calls
    // close() again; the second call has nothing left to stop.
    if (!root.opened) return
    if (root.settings.reduceMotion) panel.clearBlurBeforeHiding()
    root.opened = false
    if (root.settingsActive) root.flushSettings()
    if (root.presentationProgress === 0) root.finishClose()
  }

  // Keep the last layout until it is transparent; reopening cancels cleanup.
  function finishClose() {
    if (root.opened) return
    root.armedKey = ""
    root.leaveSettingsPanel()
    root.stopQueryWork()
  }

  // Search readers belong to the visible query. An explicitly submitted AI
  // request belongs to the shell session and can finish while Spotlight is hidden.
  function stopQueryWork() {
    root.pendingCurrency = null
    Currency.cancel(root.currencySession)
    currencyDebounce.stop()
    root.stopCurrencyProcess()
    suggestDebounce.stop()
    fileDebounce.stop()
    clipboardDebounce.stop()
    tldrDebounce.stop()
    suggestProc.running = false
    fileProc.running = false
    clipboardProc.running = false
    tldrProc.running = false
    root.resetFolders()
    root.cancelPreviewRequest()
    root.preview = null
    root.previewData = null
    root.resetView("")
    root.clipboardRows = []
    root.clipboardFor = ""
    root.tldrPage = null
    root.fileReveal = null
  }

  function refreshSettings() {
    root.settingsReadStale = false
    settingsProc.running = false
    settingsProc.command = root.helperArgv(["read-settings"])
    settingsProc.running = true
  }

  // A read overtaken by a saved write has old settings, but it still brings the
  // Claude and Codex models, which a write does not report. Its OpenCode list is
  // always empty; refreshAiModels fetches that one.
  function finishSettingsRead(raw) {
    var reply = root.helperReply(raw)
    if (reply && reply.aiModels) root.aiModels = {
      claude: reply.aiModels.claude || [],
      codex: reply.aiModels.codex || [],
      opencode: root.aiModels.opencode
    }
    if (!root.settingsReadStale) root.loadSettings(raw)
  }

  // The OpenCode catalog comes from a CLI call, so an ordinary settings read
  // must not trigger it. The picker asks for it when OpenCode is selected.
  function refreshAiModels(provider) {
    if (provider !== "opencode" || root.aiModelsLoading) return
    root.aiModelsLoading = true
    aiModelsProc.running = false
    aiModelsProc.command = root.helperArgv(["read-ai-models", provider])
    aiModelsProc.running = true
  }

  function refreshUsage() {
    usageReadProc.running = false
    usageReadProc.command = root.helperArgv(["read-usage"])
    usageReadProc.running = true
  }

  // Read once, when the host injects its shell: the file is packaged and only
  // an Omarchy update changes it, which restarts the shell anyway.
  function refreshHides() {
    if (!root.shell || root.shell.appLibrary) return
    hidesProc.running = false
    hidesProc.command = root.helperArgv(["read-hides"])
    hidesProc.running = true
  }

  function loadHides(raw) {
    var reply = root.helperReply(raw)
    root.appHides = Apps.hiddenMap(reply ? reply.hides : null)
  }

  // Read when the host injects its shell and again on every open, because
  // what is installed or switched on decides which rows there are. Opening
  // never waits for it: the last answer stays up until the new one lands.
  function refreshMenuCommands() {
    if (!root.shell || menuCommandsProc.running) return
    menuCommandsProc.command = root.helperArgv(["read-menu"])
    menuCommandsProc.running = true
  }

  function loadMenuCommands(raw) {
    if (raw && raw === root.menuReply) return
    var reply = root.helperReply(raw)
    root.menuFailed = !reply || !Array.isArray(reply.items) || !reply.items.length
    if (!root.menuFailed) {
      var known = {}
      var catalogue = Commands.commands()
      for (var k = 0; k < catalogue.length; k++) {
        var id = Commands.argvId(catalogue[k].argv)
        if (id) known[id] = catalogue[k].key
      }
      root.menuReply = raw
      root.menuItems = reply.items
      root.menuCommands = Menu.commands(reply.items, known, Commands.argvId)
      root.curatedCommands = Menu.curated(catalogue, reply.items, known, Commands.argvId)
    }
    if (root.opened) root.rebuild()
  }

  function refreshPluginCommands() {
    root.pluginCommands = []
    pluginsProc.running = false
    pluginsProc.command = root.helperArgv(["read-plugins"])
    pluginsProc.running = true
  }

  function loadPluginCommands(raw) {
    var reply = root.helperReply(raw)
    root.pluginCommands = Commands.fromPlugins(reply ? reply.plugins : [], root.pluginId)
    if (root.opened) root.rebuild()
  }

  function refreshReminders() {
    remindersProc.running = false
    remindersProc.command = root.helperArgv(["reminders"])
    remindersProc.running = true
  }

  function refreshToggleStates() {
    toggleStatesProc.running = false
    toggleStatesProc.command = root.helperArgv(["toggle-states"])
    toggleStatesProc.running = true
  }

  function loadToggleStates(raw) {
    var reply = root.helperReply(raw)
    var states = (reply && reply.states && typeof reply.states === "object") ? reply.states : {}
    var out = ({})
    for (var id in states)
      if (states[id] === true || states[id] === false) out[id] = states[id]
    root.toggleStates = out
  }

  // The label under the cursor names what Enter will do, so a toggle row says
  // which way it is about to go rather than a generic "Run".
  function primaryLabelFor(r) {
    var id = (r && r.payload) ? r.payload.stateId : ""
    if (id && root.toggleStates[id] !== undefined)
      return root.toggleStates[id] === true ? "Turn off" : "Turn on"
    return r ? r.primaryLabel : ""
  }

  // Escape and successful activations go through here so the shell's
  // openPanelIds stays in step — otherwise the next toggle would try to hide
  // an overlay that is already gone.
  function dismiss() {
    root.close()
    if (root.shell && typeof root.shell.hide === "function") root.shell.hide(root.pluginId)
  }

  function toggle() {
    // The current shortcut pressed while the recorder step is up: show it as
    // "already your shortcut" instead of closing the tour.
    if (root.opened && root.tourActive && tour.step === 1) {
      tour.selected = root.tourBinding.current
      return
    }
    if (root.opened) root.dismiss()
    else root.open("{}")
  }

  // The file still says first run until the tour's queued write lands; the
  // queue already knows better.
  function setupPending() {
    return root.settings.setupCompleted === false
      && root.settingsWrites.pending.setupCompleted !== true
      && root.settingsWrites.active.setupCompleted !== true
  }

  function resumeTour() {
    if (tour.started && !tour.singleStep) {
      root.tourActive = true
      root.readBinding()
      tour.focusStep()
    } else root.showTour(0, false)
  }

  function editSettingsFile() {
    root.dismiss()
    root.editAfterSave = true
    root.openEditorWhenSaved()
  }

  // The editor must show the file with the panel's last edits in it. A failed
  // write will not land by itself, so it does not hold the editor back.
  function openEditorWhenSaved() {
    var writes = root.settingsWrites
    if (!root.editAfterSave || Object.keys(writes.active).length
        || (Object.keys(writes.pending).length && !writes.failed)) return
    root.editAfterSave = false
    maintenanceProc.running = false
    maintenanceProc.action = "settings"
    maintenanceProc.command = root.helperArgv(["ensure-settings"])
    maintenanceProc.running = true
  }

  function openDataFolder() {
    maintenanceProc.running = false
    maintenanceProc.action = "data"
    maintenanceProc.command = root.helperArgv(["ensure-data"])
    maintenanceProc.running = true
  }

  function resetLearning() {
    root.pendingUsage = ""
    usageReadProc.running = false
    usageWriteProc.running = false
    maintenanceProc.running = false
    maintenanceProc.action = "reset"
    maintenanceProc.command = root.helperArgv(["reset-usage"])
    maintenanceProc.running = true
  }

  function showSettingsPanel() {
    input.text = ""
    root.armedKey = ""
    root.tourActive = false
    root.settingsActive = true
    root.readBinding()
    settingsPanel.open()
  }

  function leaveSettingsPanel() {
    if (!root.settingsActive) return
    root.settingsActive = false
    root.flushSettings()
  }

  function closeSettingsPanel() {
    root.leaveSettingsPanel()
    if (root.opened) Qt.callLater(function() { input.forceActiveFocus() })
  }

  function queueSettings(patch) {
    root.settingsWrites = SettingsQueue.add(root.settingsWrites, patch)
    settingsWriteDebounce.restart()
  }

  function flushSettings() {
    settingsWriteDebounce.stop()
    if (settingsWriteProc.running) return
    var next = SettingsQueue.take(root.settingsWrites)
    if (!next.patch) return
    root.settingsWrites = next.state
    settingsWriteProc.stdinEnabled = true
    settingsWriteProc.command = root.helperArgv(["write-settings"])
    settingsWriteProc.running = true
    settingsWriteProc.write(JSON.stringify(next.patch))
    settingsWriteProc.stdinEnabled = false
  }

  function completeSettingsWrite(raw) {
    var reply = root.helperReply(raw)
    if (reply) {
      root.settingsSaveError = ""
      root.settingsReadStale = true
      root.loadSettings(raw)
    } else {
      root.settingsSaveError = root.helperError(raw)
      if (!root.settingsActive) Util.execArgv(["notify-send", "-u", "critical",
        "Spotlight settings not saved",
        (root.settingsSaveError || "Check the file") + ". Reopen Spotlight Settings to retry."])
    }
    root.settingsWrites = SettingsQueue.settle(root.settingsWrites, !!reply)
    if (reply) root.flushSettings()
    root.openEditorWhenSaved()
  }

  function showTour(step, single) {
    input.text = ""
    root.armedKey = ""
    root.bindingState = ""
    root.tourActive = true
    tour.start(Object.assign({}, root.settings, root.settingsWrites.active,
                             root.settingsWrites.pending), step, single)
    root.readBinding()
  }

  // An empty patch means the tour was only looked at (single-step Done, or Esc
  // on the shortcut chooser).
  function finishTour(patch) {
    root.tourActive = false
    if (Object.keys(patch || {}).length > 0) {
      root.queueSettings(patch)
      root.flushSettings()
    }
    if (root.tourFromSettings) {
      root.tourFromSettings = false
      root.showSettingsPanel()
    } else Qt.callLater(function() { input.forceActiveFocus() })
  }

  function readBinding() {
    bindingProc.running = false
    bindingProc.action = "read"
    bindingProc.command = root.helperArgv(["read-binding"])
    bindingProc.running = true
  }

  function writeBinding(chord) {
    root.bindingState = "busy"
    bindingProc.running = false
    bindingProc.action = "write"
    bindingProc.command = root.helperArgv(["write-binding", chord])
    bindingProc.running = true
  }

  function revertBinding() {
    root.bindingState = "busy"
    bindingProc.running = false
    bindingProc.action = "revert"
    bindingProc.command = root.helperArgv(["revert-binding"])
    bindingProc.running = true
  }

  // Chords arrive in two spellings (bindings.lua and the keybindings menu),
  // so every one is canonicalized before the tour compares them.
  function loadBinding(reply) {
    var bound = {}
    var raw = (reply && reply.bound && typeof reply.bound === "object") ? reply.bound : {}
    for (var key in raw) {
      if (!Object.prototype.hasOwnProperty.call(raw, key)) continue
      var chord = Chord.normalize(key)
      if (chord && !Object.prototype.hasOwnProperty.call(bound, chord))
        bound[chord] = String(raw[key]).slice(0, 80)
    }
    var unknownMods = (reply && Array.isArray(reply.unknownMods)) ? reply.unknownMods : null
    root.tourBinding = {
      current: Chord.normalize(reply && reply.current ? reply.current : ""),
      previous: Chord.normalize(reply && reply.previous ? reply.previous : ""),
      managed: !!(reply && reply.managed === true),
      bound: bound,
      unknownMods: unknownMods
    }
    // First run only: claim the recommended chord when Spotlight has no
    // shortcut and nothing else holds it. Absence from `bound` only means
    // free where the table can speak: a helper that could not read the live
    // keybindings answers bound: null, and one that read them but could not
    // name every bind under a modifier set lists it in unknownMods. Either
    // way nothing is taken.
    if (!root.autoBindDone && root.settings.setupCompleted === false) {
      root.autoBindDone = true
      if (root.tourBinding.current === ""
          && Chord.isKnown(root.defaultChord, reply && reply.bound, unknownMods)
          && !Object.prototype.hasOwnProperty.call(bound, root.defaultChord))
        root.writeBinding(root.defaultChord)
    }
  }

  function bumpUsage(row) {
    if (!root.settings.learningEnabled || !row || !row.stableId) return
    if (row.resultType !== "app" && row.resultType !== "window"
        && row.resultType !== "file" && row.resultType !== "action") return
    var now = Date.now()
    var contexts = Query.contextKeys(Query.parse(root.query))
    var next = Frecency.bump(root.usage, row.stableId, contexts, row.learningMeta, now)
    root.usage = next
    root.persistUsage(JSON.stringify(next))
  }

  function loadUsage(raw) {
    var reply = root.helperReply(raw)
    // adopt() rebuilds the store as a null-prototype map. The helper has
    // already dropped anything that is not one of our own keys, and this is
    // the second half of the same guarantee: on an ordinary object a key of
    // `__proto__` is an assignment to the prototype rather than an entry, so
    // one such line in the file would quietly reshape every lookup after it.
    root.usage = Frecency.adopt(reply ? reply.usage : null, Date.now())
  }

  // Writes go through the helper too: a locked, atomic 0600 replacement inside
  // a directory it has verified it owns. Only one write is ever in flight, and
  // a bump that lands during one is folded into the next.
  property string pendingUsage: ""

  function persistUsage(json) {
    root.pendingUsage = json
    root.flushUsage()
  }

  function flushUsage() {
    if (usageWriteProc.running || !root.pendingUsage) return
    var payload = root.pendingUsage
    root.pendingUsage = ""
    usageWriteProc.stdinEnabled = true
    usageWriteProc.command = root.helperArgv(["write-usage"])
    usageWriteProc.running = true
    usageWriteProc.write(payload)
    usageWriteProc.stdinEnabled = false
  }

  // Settings arrive type-checked and clamped. Engine and currency membership
  // are checked here against the catalogs used by their providers.
  function loadSettings(raw) {
    var reply = root.helperReply(raw)
    var parsed = (reply && reply.settings) ? reply.settings : {}
    var oldCurrency = root.settings.defaultCurrency
    var oldRates = root.settings.currencyRates
    var oldAi = root.settings.aiEnabled === true
    var oldAiProvider = AiOptions.provider(root.settings.aiProvider)
    function clamped(value, min, max, fallback) {
      return isFinite(value) ? Util.clamp(value, min, max) : fallback
    }
    root.settings = {
      webSuggestions: parsed.webSuggestions === true,
      currencyRates: parsed.currencyRates !== false,
      searchEngine: Web.canonicalEngine(parsed.searchEngine),
      defaultCurrency: Currency.defaultCode(parsed.defaultCurrency),
      fileSearch: parsed.fileSearch !== false,
      fileSearchAlways: parsed.fileSearchAlways !== false,
      clipboardSearch: parsed.clipboardSearch !== false,
      clipboardSearchAlways: parsed.clipboardSearchAlways !== false,
      previewPane: parsed.previewPane !== false,
      reduceMotion: parsed.reduceMotion === true,
      learningEnabled: parsed.learningEnabled !== false,
      aiEnabled: parsed.aiEnabled === true,
      aiProvider: AiOptions.provider(parsed.aiProvider),
      aiModel: typeof parsed.aiModel === "string" ? parsed.aiModel : "",
      aiEffort: typeof parsed.aiEffort === "string" ? parsed.aiEffort : "",
      aiWebSearch: parsed.aiWebSearch === true,
      artifactSettings: parsed.artifactSettings || ({ weather: { defaultLocation: "" } }),
      maxResults: clamped(parsed.maxResults, 8, root.maxGlobalResults, 20),
      maxApps: clamped(parsed.maxApps, 3, root.maxAppRows, 8),
      maxSuggestions: clamped(parsed.maxSuggestions, 0, 8, 4),
      verticalPosition: clamped(parsed.verticalPosition, 0, 100, 50),
      horizontalPosition: clamped(parsed.horizontalPosition, 0, 100, 50),
      // Not clamped(): Number.isFinite refuses a numeric string that isFinite accepts.
      cardOpacity: Number.isFinite(parsed.cardOpacity)
        ? Util.clamp(parsed.cardOpacity, 0, 1) : 0.60,
      setupCompleted: parsed.setupCompleted !== false
    }
    // First run: the flag usually lands after open() has already drawn the
    // search card, so the tour is raised from here as well.
    if (root.opened && !root.tourActive && !root.settingsActive && root.setupPending())
      root.resumeTour()
    // resumeTour has just read the binding when the launcher is open; only
    // a closed launcher needs a read of its own.
    if (root.settings.setupCompleted === false && !root.autoBindDone && !root.tourActive)
      root.readBinding()
    if (root.opened && (oldCurrency !== root.settings.defaultCurrency
        || oldRates !== root.settings.currencyRates)) {
      root.pendingCurrency = null
      if (oldRates !== root.settings.currencyRates) {
        Currency.cancel(root.currencySession)
        currencyDebounce.stop()
        root.stopCurrencyProcess()
      }
      root.updateCurrency()
      if (root.currencyQuery(Query.parse(root.query).text)) {
        suggestDebounce.stop()
        suggestProc.running = false
        root.suggestionRows = []
        root.suggestionFor = ""
      }
      root.rebuild()
    }
    if (oldAi && !root.settings.aiEnabled) root.stopAi()
    if (root.opened && (oldAi !== root.settings.aiEnabled
        || oldAiProvider !== root.settings.aiProvider)) {
      root.rebuild()
    }
  }

  function currencyQuery(text) {
    return Currency.parse(text, root.settings.defaultCurrency)
  }

  function stopAi() {
    root.aiGeneration += 1
    if (root.aiProcess) root.aiProcess.running = false
    root.aiProcess = null
    root.aiActive = false
    root.aiBusy = false
    root.aiError = ""
    root.aiProgress = ""
    root.aiResult = null
    root.aiQuery = ""
  }

  function notifyAiFinished(succeeded) {
    if (root.opened && root.aiActive && !root.settingsActive && !root.tourActive) return
    Util.execArgv(["omarchy", "notification", "send", "--app-name", "Spotlight", "-g", "󰊠", "-u", "low",
      succeeded ? "Spotlight answer is ready" : "Spotlight AI could not finish",
      succeeded ? "Open Spotlight to read your answer." : "Open Spotlight to review the error.",
      "--exec", "omarchy-shell", "shell", "summon", root.pluginId, "{}"])
  }

  function failAi(message) {
    root.aiBusy = false
    root.aiError = message
    root.notifyAiFinished(false)
  }

  function startAi() {
    var parsed = Query.parse(root.query)
    if (!root.settings.aiEnabled || parsed.filter !== "ai" || !parsed.text) return
    root.aiReadPosition = 0
    root.stopAi()
    root.aiQuery = root.query
    root.aiActive = true
    root.aiBusy = true
    var run = aiProcessComponent.createObject(root, { generation: root.aiGeneration })
    if (!run) {
      root.aiBusy = false
      root.aiError = "Could not start AI"
      return
    }
    root.aiProcess = run
    run.stdinEnabled = true
    var weatherRequest = WeatherIntent.isWeather(parsed.text)
    var weatherLocation = root.settings.aiWebSearch && weatherRequest
      ? ((root.settings.artifactSettings || {}).weather || {}).defaultLocation || "" : ""
    run.command = root.helperArgv(["ai", root.settings.aiProvider,
      root.settings.aiModel, root.settings.aiEffort, root.settings.aiWebSearch ? "true" : "false",
      weatherRequest ? "true" : "false"])
    run.running = true
    run.write(JSON.stringify({ query: parsed.text, weatherLocation: weatherLocation }))
    run.stdinEnabled = false
  }

  function handleAiLine(raw, generation) {
    if (generation !== root.aiGeneration || !root.aiBusy) return false
    var reply = root.helperReply(raw)
    if (!reply) {
      root.failAi(root.helperError(raw) || "AI did not return an answer")
      return true
    }
    if (reply.event === "progress" && typeof reply.text === "string") {
      root.aiProgress = (root.aiProgress + reply.text).slice(-2400)
      return false
    }
    if (reply.event === "result" && reply.result) {
      root.aiBusy = false
      root.aiResult = reply.result
      root.aiReadPosition = 0
      root.notifyAiFinished(true)
      return true
    }
    return false
  }

  function row(spec) {
    return {
      key: String(spec.key || "").slice(0, 2048),
      kind: String(spec.kind || "noop").slice(0, 32),
      title: String(spec.title || "").slice(0, root.maxTitleChars),
      subtitle: String(spec.subtitle || "").slice(0, root.maxSubtitleChars),
      section: String(spec.section || "").slice(0, root.maxTitleChars),
      accessory: String(spec.accessory || "").slice(0, 128),
      icon: String(spec.icon || "").slice(0, 128),
      iconFont: String(spec.iconFont || "").slice(0, 64),
      image: String(spec.image || "").slice(0, 2048),
      mono: spec.mono === true,
      primaryLabel: spec.primaryLabel || (spec.kind === "noop" ? "" : "Open"),
      secondaryLabel: spec.secondaryLabel || "",
      confirm: spec.confirm === true
        || ((spec.kind === "shell" || spec.kind === "menu-route")
          && Commands.needsConfirm(String(spec.key || ""), spec.payload ? spec.payload.argv || spec.payload.action : null)),
      keywords: String(spec.keywords || "").slice(0, 2048),
      matchText: String(spec.matchText || ""),
      resultType: String(spec.resultType || "intent"),
      stableId: String(spec.stableId || "").slice(0, 512),
      textMatch: isFinite(spec.textMatch) ? Number(spec.textMatch) : -1,
      recencyBonus: 0,
      frequencyBonus: 0,
      contextBonus: 0,
      tieRank: isFinite(spec.tieRank) ? Number(spec.tieRank) : NaN,
      learningMeta: spec.learningMeta || null,
      payload: spec.payload || ({})
    }
  }

  // Intent rows answer the query directly, so they sort above search.
  function intentRows(q, filter) {
    var out = []

    var calc = (!filter || filter === "calc") ? Calc.evaluate(q) : null
    if (calc) {
      out.push(root.row({
        key: "calc", kind: "copy",
        title: calc.text, subtitle: q.replace(/^=/, "").trim(),
        accessory: "Calculator", icon: "󰃬", mono: true,
        primaryLabel: "Copy result",
        payload: { text: calc.text.replace(/\s/g, ""), value: calc.value }
      }))
    }

    var unit = (!filter || filter === "unit") ? Units.convert(q) : null
    if (unit) {
      out.push(root.row({
        key: "unit", kind: "copy",
        title: unit.text, subtitle: unit.detail,
        accessory: "Conversion", icon: "󰑤", mono: true,
        primaryLabel: "Copy result",
        payload: { text: unit.text.replace(/\s/g, ""), related: Units.related(unit, 5) }
      }))
    }

    var currency = (!unit && (!filter || filter === "unit")) ? root.currencyQuery(q) : null
    if (currency) {
      var cached = currency.expression ? root.currencySession
        : Currency.entry(root.currencySession, currency.key)
      var converted = Currency.result(currency, cached, Date.now(), Units.formatNumber)
      var waiting = currencyDebounce.running || root.currencySession.request !== null
      out.push(root.row({
        key: "currency", kind: converted ? "copy" : waiting ? "currency-wait" : "noop",
        title: converted ? converted.text : (waiting ? "Loading exchange rate…" : "Exchange rate unavailable"),
        subtitle: converted ? converted.detail : (currency.expression ? currency.source
          : currency.base) + " → " + currency.quote + " · Frankfurter",
        accessory: "Currency", section: "Conversions", icon: "󰑤", mono: true,
        primaryLabel: converted ? "Copy result" : waiting ? "Copy when ready" : "",
        payload: converted ? {
          text: converted.copy, amount: currency.amount, base: currency.base || "",
          quote: currency.quote, expression: !!currency.expression,
          source: currency.expression ? currency.source
            : Units.formatNumber(currency.amount) + " " + currency.base,
          rate: !currency.expression && cached && cached.rate ? cached.rate.rate
            : (currency.base === currency.quote ? 1 : NaN),
          date: !currency.expression && cached && cached.rate ? cached.rate.date : "",
          steps: currency.expression ? Currency.steps(currency, root.currencySession) : null
        } : ({})
      }))
    }

    var reminderText = filter === "reminder" ? "reminder " + q : q
    var reminder = (!filter || filter === "reminder")
      ? NaturalTime.parseReminder(reminderText) : null
    if (reminder && !reminder.needsTime && reminder.message) {
      out.push(root.row({
        key: "reminder.create", kind: "reminder",
        title: reminder.message,
        subtitle: "Notify " + reminder.label + " · in " + NaturalTime.formatDuration(reminder.minutes),
        accessory: "Reminder", icon: "󰢌",
        primaryLabel: "Set reminder",
        payload: { minutes: reminder.minutes, message: reminder.message }
      }))
    } else if (reminder && reminder.needsTime) {
      out.push(root.row({
        key: "reminder.hint", kind: "noop",
        title: reminder.message || "Set a reminder",
        subtitle: "Add a time — “in 20m”, “at 15:30”, “tomorrow at 9”",
        accessory: "Needs a time", icon: "󰢌",
        primaryLabel: ""
      }))
    }

    var eventText = filter === "calendar" ? "event " + q : q
    var event = (!filter || filter === "calendar") ? NaturalTime.parseEvent(eventText) : null
    if (event) {
      out.push(root.row({
        key: "event.create", kind: "event",
        title: event.title,
        subtitle: event.label + " · " + (event.allDay ? "All day" : NaturalTime.formatDuration(event.durationMinutes)),
        accessory: "Calendar", icon: "󰸗",
        primaryLabel: "Add to Google Calendar",
        secondaryLabel: "Save .ics file",
        payload: {
          title: event.title,
          allDay: event.allDay === true,
          // An all-day event travels as a plain date on both sides; DTEND and
          // the Google range are exclusive, which is why end is the next day.
          start: event.allDay ? NaturalTime.toDateBasic(event.start) : NaturalTime.toUtcBasic(event.start),
          end: event.allDay ? NaturalTime.toDateBasic(event.end) : NaturalTime.toUtcBasic(event.end),
          stamp: NaturalTime.toUtcBasic(event.start)
        }
      }))
    }

    var url = (!filter || filter === "web") ? Web.detectUrl(q) : ""
    if (url) {
      var isJam = Web.isSpotifyJamUrl(url)
      if (isJam) {
        out.push(root.row({
          key: "url.jam", kind: "spotifyjam",
          title: "Open Spotify Jam", subtitle: "Convert and join the Jam in Spotify",
          accessory: "Spotify", icon: "󰓇",
          primaryLabel: "Open Jam in Spotify",
          payload: { url: url }
        }))
      } else {
        out.push(root.row({
          key: "url.open", kind: "url",
          title: url.replace(/^https?:\/\//, ""), subtitle: url,
          accessory: "Web", icon: "󰖟",
          primaryLabel: "Open in browser",
          payload: { url: url }
        }))
      }
    }

    for (var i = 0; i < out.length; i++) out[i].textMatch = Fuzzy.MATCH_EXACT
    return out
  }

  function bangRows(q) {
    var bang = Web.bang(q)
    if (!bang) return []
    // "tr … to german" drops the target off the end of the query, so the row has
    // to show what is actually going to be translated and where it is going.
    var target = bang.key === "tr" ? Web.translation(bang.query) : null
    var text = target ? target.text : bang.query
    var label = target ? "Translate to " + target.name : "Search " + bang.engine.name
    return [root.row({
      key: "bang." + bang.key, kind: "url",
      title: text, subtitle: label,
      accessory: "Web", icon: bang.engine.icon,
      primaryLabel: label,
      matchText: text,
      resultType: "bang",
      payload: { url: Web.searchUrl(bang.query, bang.key) }
    })]
  }

  // The public plugin API exposes visibility through sortedEntries("").
  // Match locally so generated web-app IDs cannot leak into search results.
  function appEntries(q) {
    var values = []
    var hidden = null
    if (root.appLibrary) {
      values = root.appLibrary.sortedEntries("").map(function(row) { return row.entry })
    } else {
      try { values = DesktopEntries.applications.values || [] } catch (e) { return [] }
      hidden = root.appHides
    }
    return Apps.sortedEntries(values, q, hidden,
      root.maxAppCandidates, root.maxAppCandidates * 8)
  }

  function appName(entry) {
    return root.appLibrary ? root.appLibrary.entryName(entry) : Apps.entryName(entry)
  }

  function appSubtext(entry) {
    return root.appLibrary ? root.appLibrary.entrySubtext(entry) : Apps.entrySubtext(entry)
  }

  // AppLibrary keeps its own index of icons installed after the shell started,
  // because this process's themed-icon cache never re-scans. Without it, the
  // themed lookup is what there is, and an app installed since login falls
  // back to the generic icon rather than showing none.
  function appIcon(icon) {
    if (root.appLibrary) return root.appLibrary.iconSource(icon)
    var value = String(icon || "")
    if (value.length === 0) return Quickshell.iconPath("application-x-executable", true)
    if (value.indexOf("file://") === 0 || value.indexOf("image://") === 0) return value
    if (value.charAt(0) === "/") return Util.fileUrl(value)
    var themed = Quickshell.iconPath(value, true)
    return themed.length > 0 ? themed : Quickshell.iconPath("application-x-executable", true)
  }

  // The launch Omarchy itself performs, minus its OSD: gtk-launch resolves the
  // desktop id — including ids with spaces and ones UWSM rejects — and
  // uwsm-app puts the app under app-graphical.slice rather than leaving it a
  // child of the shell's own unit.
  function launchApp(appId, name) {
    if (root.appLibrary) {
      root.appLibrary.launch(appId, name)
      return
    }
    var id = String(appId || "")
    if (!id) return
    Util.execArgv(["uwsm-app", "--", "gtk-launch", id + ".desktop"])
  }

  function appRows(q, learnedOnly) {
    var entries = root.appEntries(q)
    var limit = q ? Util.clamp(root.settings.maxApps, 3, root.maxAppRows) : root.maxAppCandidates
    var out = []
    for (var i = 0; i < entries.length; i++) {
      var entry = entries[i].entry
      var appId = String(entry.id || "")
      var key = "app:" + appId
      if (learnedOnly && !Frecency.hasItem(root.usage, key)) continue
      var name = root.appName(entry)
      var icon = root.appIcon(entry.icon)
      out.push(root.row({
        key: key,
        kind: "app",
        title: name,
        subtitle: root.appSubtext(entry),
        accessory: "App",
        image: icon,
        primaryLabel: "Open",
        keywords: Apps.entrySearchText(entry),
        resultType: "app",
        stableId: key,
        payload: {
          appId: appId, name: name,
          icon: icon,
          comment: String(entry.comment || entry.genericName || "").slice(0, 512),
          exec: String(entry.execString || "").slice(0, 512),
          categories: (entry.categories || []).slice(0, 8).map(String)
        }
      }))
      if (out.length >= limit) break
    }
    return out
  }

  function windowRows(q, learnedOnly) {
    var candidates = []
    var values = []
    try { values = ToplevelManager.toplevels.values || [] } catch (e) { return [] }

    for (var i = 0; i < values.length && i < root.maxWindowCandidates; i++) {
      var t = values[i]
      if (!t) continue
      var title = String(t.title || "").slice(0, root.maxTitleChars)
      var appId = String(t.appId || "").slice(0, 256)
      if (!title && !appId) continue
      var stableId = appId ? "window:" + appId : ""
      if (learnedOnly && !Frecency.hasItem(root.usage, stableId)) continue
      candidates.push({
        title: title || appId,
        subtitle: appId,
        keywords: "window switch focus " + appId,
        stableId: stableId,
        toplevel: t
      })
    }

    var ranked = Fuzzy.rank(candidates, q, root.maxGlobalResults)
    var out = []
    for (var j = 0; j < ranked.length; j++) {
      var candidate = ranked[j]
      out.push(root.row({
        key: "win:" + candidate.subtitle + ":" + candidate.title,
        kind: "window",
        title: candidate.title, subtitle: candidate.subtitle,
        accessory: "Window", icon: "󰖯",
        primaryLabel: "Focus window",
        secondaryLabel: "Close window",
        keywords: candidate.keywords,
        resultType: "window",
        stableId: candidate.stableId,
        payload: { toplevel: candidate.toplevel }
      }))
    }
    return out
  }

  // A package whose name only contains the query ("exit" in Perplexity) stays
  // behind a command that has it as a keyword.
  function commandMatch(c, q) {
    var matched = Fuzzy.match(c, q)
    if (c.packages && matched.tier === "substring") return Fuzzy.MATCH_METADATA - 1
    return Math.max(matched.score, c.alias ? Fuzzy.score({ title: c.alias }, q) : 0)
  }

  function commandRows(q, actionsOnly, learnedOnly) {
    var catalogue = root.curatedCommands.concat(Commands.quicklinks()).concat(root.menuCommands).concat(root.pluginCommands)
    if (actionsOnly) catalogue = catalogue.filter(function(c) { return c.kind !== "url" })
    if (learnedOnly) catalogue = catalogue.filter(function(c) {
      return c.kind !== "url" && c.kind !== "noop" && Frecency.hasItem(root.usage, "action:" + c.key)
    })
    var ranked = Fuzzy.rank(catalogue, q, root.maxAppCandidates)

    var out = []
    var packages = 0
    for (var j = 0; j < ranked.length && j < root.maxAppCandidates; j++) {
      var c = ranked[j]
      if (c.packages && !actionsOnly && ++packages > root.maxPackageRows) continue
      var isWeb = c.kind === "url"
      var isPlugin = c.kind === "summon" && c.key.indexOf("plugin:") === 0
      out.push(root.row({
        key: "cmd:" + c.key,
        kind: c.kind,
        title: c.title, subtitle: c.subtitle,
        accessory: c.label || (isWeb ? "Web" : (isPlugin ? "Plugin" : "Action")),
        icon: c.icon, iconFont: c.iconFont,
        primaryLabel: c.primaryLabel || (isWeb ? "Open in browser" : (isPlugin ? "Open" : "Run")),
        secondaryLabel: c.secondaryLabel,
        textMatch: root.commandMatch(c, q), tieRank: c.tieRank || 0,
        keywords: c.keywords,
        resultType: isWeb ? "web" : "action",
        stableId: isWeb ? "" : "action:" + c.key,
        payload: c.payload || {
          argv: c.argv || [], id: c.id || "", url: c.url || "",
          stateId: c.state || ""
        }
      }))
    }
    return out
  }

  // A tldr page keeps its own order: every row scores as an exact match, so
  // ranking falls through to tieRank, which is the position on the page.
  function tldrResultRows() {
    var page = root.tldrPage
    if (!page) return []
    var out = []
    function push(spec) {
      spec.accessory = "tldr"
      spec.section = spec.section || "Command help"
      spec.textMatch = Fuzzy.MATCH_EXACT
      spec.tieRank = out.length
      out.push(root.row(spec))
    }
    if (page.found !== true) {
      push({ key: "tldr.none", kind: "noop", icon: "󰋼", primaryLabel: "",
             title: "No tldr page for “" + page.page + "”" })
      return out
    }
    push({ key: "tldr.head", kind: "noop", icon: "󰋼", primaryLabel: "",
           title: page.title, subtitle: page.description })
    var examples = page.examples
    for (var i = 0; i < examples.length; i++) {
      // Each example sits under its own description heading, so the row is the command alone.
      push({ key: "tldr.ex:" + i, kind: "copy", icon: "󰆍", mono: true,
             section: examples[i].description, title: examples[i].command,
             primaryLabel: "Copy command", secondaryLabel: "Open in terminal",
             payload: { text: examples[i].command } })
    }
    if (page.url) push({ key: "tldr.url", kind: "url", icon: "󰖟", section: "More information",
                         title: page.url, payload: { url: String(page.url) } })
    return out
  }

  function viewResultRows(name, q) {
    var specs = Views.rows(name, Query.viewDetails(name),
      { state: root.viewState, entries: root.viewRows, partial: root.viewPartial }, q, Fuzzy.match)
    var out = []
    for (var i = 0; i < specs.length; i++) out.push(root.row(specs[i]))
    return out
  }

  // Apps are part of the real menu's search too, so whoever puts `menu:` on
  // its shortcut still launches them from there; an app wins an equal match.
  function menuRows(text) {
    var at = Menu.locate(root.menuItems, text)
    var section = Menu.heading(at)
    var out = (at.item ? at.item.apps : at.text) ? root.appRows(at.text) : []
    out = out.concat(Menu.rows(root.menuItems, at))
    if (at.text) out = Fuzzy.rank(out, at.text, root.maxViewEntries)
    out = out.map(function(r) { return r.label ? root.row(Object.assign({ accessory: r.label }, r)) : r })
    if (!root.menuItems.length) {
      out.push(root.row({ key: "menu.status", kind: "noop", icon: "󰣇", primaryLabel: "",
        title: root.menuFailed ? "The Omarchy menu could not be read" : "Loading the Omarchy menu…" }))
      if (root.menuFailed) out.push(root.row({ key: "menu.real", kind: "summon", icon: "󰣇",
        title: "Open the Omarchy menu itself", payload: { id: "omarchy.menu" } }))
    } else if (!out.length) {
      out.push(root.row({ key: "menu.none", kind: "noop", icon: "󰣇", primaryLabel: "",
        title: "No matching menu entries" }))
    }
    for (var j = 0; j < out.length; j++) out[j].section = section
    return out
  }

  function leaveMenu() {
    var back = Menu.back(root.menuItems, Query.parse(root.query).text)
    if (!back) return false
    input.text = back.query
    var index = root.indexOfKey(back.key)
    if (index >= 0) {
      root.selectedIndex = index
      root.pinnedKey = back.key
    }
    return true
  }

  // The keys the real menu moves with. While a search is being typed the
  // arrows and Backspace stay with the text until the cursor is in the list.
  function menuKey(event) {
    var parsed = Query.parse(root.query)
    if (parsed.filter !== "menu" || event.modifiers !== Qt.NoModifier
        || input.selectedText.length > 0 || input.cursorPosition < input.text.length) return false
    var typed = Menu.locate(root.menuItems, parsed.text).text
    if (event.key === Qt.Key_Escape) {
      if (typed) return root.leaveMenu()
      if (!root.openedInMenu) return false
      root.dismiss()
      return true
    }
    if (event.key === Qt.Key_Backspace) return !typed && root.leaveMenu()
    if (typed && !root.navigatingResults) return false
    if (event.key === Qt.Key_Left) return root.leaveMenu()
    var r = root.rows[root.targetIndex()]
    if (event.key !== Qt.Key_Right || !r || r.kind !== "view") return false
    root.completeView(r)
    return true
  }

  function clipboardSearchTarget(q) {
    if (!root.settings.clipboardSearch) return null
    var parsed = Query.parse(q)
    if (parsed.filter === "clipboard")
      return parsed.empty ? null : { pattern: parsed.text, explicit: true }
    if (parsed.filter) return null
    if (root.settings.clipboardSearchAlways && parsed.text.length >= 2)
      return { pattern: parsed.text, explicit: false }
    return null
  }

  // Keep the list to titles and tokens. The helper resolves the selected body
  // for copy or a bounded preview.
  function clipboardResultRows(q) {
    var target = root.clipboardSearchTarget(q)
    if (!target || root.clipboardFor !== String(q || "").trim()) return []
    var ranked = Fuzzy.rank(root.clipboardRows, target.pattern, root.maxClipboardRows)
    var out = []
    for (var i = 0; i < ranked.length; i++) {
      out.push(root.row({
        key: "clip:" + ranked[i].index,
        kind: "clipcopy",
        title: ranked[i].title, subtitle: "",
        accessory: "Clipboard", icon: "󰅌", mono: true,
        primaryLabel: "Copy to clipboard",
        matchText: target.pattern,
        resultType: "clipboard",
        payload: { token: ranked[i].token, key: ranked[i].key }
      }))
    }
    return out
  }

  function reminderListRows(q) {
    if (!/^reminders?$/i.test(String(q || "").trim())) return []
    if (root.reminderRows.length === 0) {
      return [root.row({
        key: "reminder.none", kind: "noop",
        title: "No active reminders", subtitle: "Try “remind me in 20m to …”",
        accessory: "", icon: "󰢌", primaryLabel: "",
        textMatch: Fuzzy.MATCH_EXACT
      })]
    }
    var out = []
    for (var i = 0; i < root.reminderRows.length && i < root.maxReminderRows; i++) {
      var r = root.reminderRows[i]
      out.push(root.row({
        key: "reminder.active." + i,
        kind: "noop",
        title: String(r.label || ""),
        subtitle: "in " + String(r.remaining || "") + " · at " + String(r.atTime || ""),
        accessory: "Reminder", icon: "󰔟", primaryLabel: "",
        textMatch: Fuzzy.MATCH_EXACT
      }))
    }
    out.push(root.row({
      key: "reminder.clear", kind: "shell",
      title: "Clear all reminders", subtitle: root.reminderRows.length + " active",
      accessory: "Action", icon: "󰩹",
      primaryLabel: "Clear", resultType: "action", stableId: "action:reminder.clear",
      payload: { argv: ["omarchy", "reminder", "clear"] }
    }))
    return out
  }

  function fileResultRows(q) {
    // Results arrive asynchronously. Do not show the previous file query while
    // the helper is still answering the current one.
    if (root.fileFor !== String(q || "").trim() || root.fileRows.length === 0) return []
    var target = root.fileSearchTarget(q)
    if (!target) return []
    var limit = target.implicit
      ? Math.min(root.maxUnifiedFileRows, Math.max(1, Math.floor(root.settings.maxResults / 2)))
      : root.maxFileRows
    var out = []
    for (var i = 0; i < root.fileRows.length && i < limit; i++) {
      var f = root.fileRows[i]
      out.push(root.row({
        key: "file:" + f.path,
        kind: "file",
        title: f.name, subtitle: f.dir,
        accessory: f.isDir ? "Folder" : "File",
        icon: f.isDir ? "󰉋" : "󰈔",
        primaryLabel: "Open",
        secondaryLabel: f.isDir ? "Open parent folder" : "Show in folder",
        matchText: target.pattern,
        resultType: "file",
        stableId: f.id ? "file:" + f.id : "",
        tieRank: i,
        learningMeta: { path: f.path, name: f.name, dir: f.dir, isDir: f.isDir },
        payload: { path: f.path, dir: f.dir }
      }))
    }
    return out
  }

  function learnedFileRows() {
    var out = []
    var items = root.usage && root.usage.items ? root.usage.items : ({})
    var ids = Object.keys(items)
    for (var i = 0; i < ids.length; i++) {
      var entry = items[ids[i]]
      var f = entry && entry.meta
      if (ids[i].indexOf("file:") !== 0 || !f || !f.path) continue
      out.push(root.row({
        key: "idle:" + ids[i], kind: "file",
        title: f.name, subtitle: f.dir,
        accessory: f.isDir ? "Folder" : "File",
        icon: f.isDir ? "󰉋" : "󰈔",
        primaryLabel: "Open", secondaryLabel: f.isDir ? "Open parent folder" : "Show in folder",
        resultType: "file", stableId: ids[i], textMatch: 0,
        learningMeta: f, payload: { path: f.path, dir: f.dir }
      }))
    }
    return out
  }

  // Ranks one source on its own and keeps the head, so a cap selects the best
  // rows of that section rather than whichever ones the catalogue listed first.
  function idleSlice(list, limit) {
    return root.globallyRank(list, "").slice(0, limit)
  }

  function idleRows() {
    var fallback = root.appRows("", false)
    var learned = root.settings.learningEnabled && root.usage && root.usage.items
      && Object.keys(root.usage.items).length > 0
    var apps = learned ? root.idleSlice(root.appRows("", true), root.idleAppRows) : []
    // Top up from the catalogue until the section is full, so a fresh install
    // still opens on a usable list rather than an empty one.
    for (var i = 0; i < fallback.length && apps.length < root.idleAppRows; i++) {
      if (!learned || !Frecency.hasItem(root.usage, fallback[i].stableId)) apps.push(fallback[i])
    }
    if (!learned) return apps
    return apps
      .concat(root.idleSlice(root.commandRows("", true, true), root.idleCommandRows))
      .concat(root.idleSlice(root.learnedFileRows(), root.idleFileRows))
      .concat(root.idleSlice(root.windowRows("", true), root.idleWindowRows))
  }

  function suggestionResultRows(q) {
    if (root.suggestionRows.length === 0) return []
    var needle = Query.parse(q).text
    var engine = String(root.settings.searchEngine || "g")
    var out = []
    for (var i = 0; i < root.suggestionRows.length; i++) {
      var s = root.suggestionRows[i]
      out.push(root.row({
        key: "sugg:" + s,
        kind: "url",
        title: s, subtitle: "",
        accessory: "Web",
        icon: Web.engineIcon(engine),
        primaryLabel: "Search " + Web.engineName(engine),
        matchText: needle,
        resultType: "web",
        payload: { url: Web.searchUrl(s, engine) }
      }))
    }
    return out
  }

  function webFallbackRows(q) {
    if (!q) return []
    if (Web.detectUrl(q)) return []
    var engine = String(root.settings.searchEngine || "g")
    return [root.row({
      key: "web.fallback", kind: "url",
      title: "Search " + Web.engineName(engine) + " for “" + q + "”",
      subtitle: "",
      accessory: "Web",
      icon: Web.engineIcon(engine),
      primaryLabel: "Search " + Web.engineName(engine),
      resultType: "web",
      textMatch: Fuzzy.MATCH_RESIDUAL,
      payload: { url: Web.searchUrl(q, engine) }
    })]
  }

  function filterHintRow(parsed) {
    return root.row({
      key: "filter.hint", kind: "noop",
      title: "Type a search after “" + parsed.raw + "”",
      subtitle: "This filter searches " + parsed.filter + " results only",
      accessory: "Hint", icon: "󰋼", primaryLabel: "",
      textMatch: Fuzzy.MATCH_EXACT
    })
  }

  function viewCompletionRows(q) {
    var views = Query.viewCompletions(q)
    var out = []
    for (var i = 0; i < views.length; i++) {
      var name = views[i]
      var details = Query.viewDetails(name)
      out.push(root.row({ key: "view:" + name, kind: "view",
        title: name + ":", subtitle: details.title,
        section: "Views", accessory: "View", icon: details.icon,
        primaryLabel: "Open view", textMatch: Fuzzy.MATCH_EXACT, tieRank: i,
        resultType: "view", payload: { query: name + ":" } }))
    }
    return out
  }

  function completeView(row) {
    input.text = String(row.payload.query)
    input.cursorPosition = input.text.length
  }

  function globallyRank(list, q) {
    var now = Date.now()
    var context = Query.contextKey(Query.parse(root.query))
    for (var i = 0; i < list.length; i++) {
      var row = list[i]
      if (row.textMatch < 0) {
        var matched = Fuzzy.score(row, row.matchText || q)
        row.textMatch = matched >= 0 ? matched : Fuzzy.MATCH_RESIDUAL
      }
      var bonus = Frecency.bonuses(root.usage, row.stableId, context, now,
        root.settings.learningEnabled)
      row.recencyBonus = bonus.recency
      row.frequencyBonus = bonus.frequency
      row.contextBonus = bonus.context
    }
    var limit = Util.clamp(root.settings.maxResults, 8, root.maxGlobalResults)
    return Ranking.rank(list, limit, q)
  }

  function resultSection(row) {
    if (!row || row.key === "filter.hint") return ""
    if (row.section) return row.section
    if (row.resultType === "app") return "Applications"
    if (row.resultType === "window") return "Windows"
    if (row.resultType === "action") return "Commands"
    if (row.resultType === "file") return "Files"
    if (row.resultType === "clipboard") return "Clipboard"
    if (row.resultType === "bang" || row.resultType === "web") return "Web"
    if (row.kind === "event") return "Calendar"
    if (row.key.indexOf("reminder.") === 0) return "Reminders"
    if (row.key === "calc") return "Calculator"
    if (row.key === "unit") return "Conversions"
    if (row.kind === "url") return "Direct links"
    return "Results"
  }

  function rebuild() {
    if (!root.opened) return
    var q = String(root.query || "").trim()
    var parsed = Query.parse(q)

    var next = []
    function push(list) { for (var i = 0; i < list.length; i++) next.push(list[i]) }

    var view = Query.isView(parsed.filter)
    if (parsed.filter === "ai") {
      next.push(root.row({
        key: "ai.ask", kind: !root.settings.aiEnabled ? "spotlight-settings" : parsed.empty ? "noop" : "ai",
        title: root.settings.aiEnabled
          ? (parsed.empty ? "Ask AI…" : "Ask " + AiOptions.label(root.settings.aiProvider))
          : "Enable AI in Spotlight Settings",
        subtitle: root.settings.aiEnabled ? parsed.text : "",
        accessory: "AI", icon: "󰚩", primaryLabel: root.settings.aiEnabled ? "Ask AI" : "Open settings"
      }))
    } else if (view) {
      push(root.viewResultRows(parsed.filter, parsed.text))
    } else if (parsed.filter === "menu") {
      push(root.menuRows(parsed.text))
    } else if (parsed.filter === "window") {
      // Like a view: `w:` lists every window and typing narrows it down.
      push(root.windowRows(parsed.text))
    } else if (parsed.empty) {
      next.push(root.filterHintRow(parsed))
    } else if (parsed.filter) {
      var searchable = parsed.text.length >= 2
      if (parsed.filter === "app" && searchable) push(root.appRows(parsed.text))
      else if (parsed.filter === "file") push(root.fileResultRows(q))
      else if (parsed.filter === "action" && searchable) push(root.commandRows(parsed.text, true))
      else if (parsed.filter === "clipboard") push(root.clipboardResultRows(q))
      else if (parsed.filter === "tldr") push(root.tldrResultRows())
      else if (parsed.filter === "web") {
        push(root.intentRows(parsed.text, "web"))
        push(root.bangRows(parsed.text))
        push(root.suggestionResultRows(q))
        push(root.webFallbackRows(parsed.text))
      } else if (parsed.filter === "calc" || parsed.filter === "unit"
          || parsed.filter === "reminder" || parsed.filter === "calendar") {
        push(root.intentRows(parsed.text, parsed.filter))
      }
    } else if (!q) {
      push(root.idleRows())
    } else {
      push(root.viewCompletionRows(q))
      push(root.intentRows(q, ""))
      push(root.reminderListRows(q))
      push(root.appRows(q))
      if (q.length >= 2) {
        push(root.windowRows(q))
        push(root.commandRows(q, false))
        push(root.fileResultRows(q))
        push(root.clipboardResultRows(q))
      }
      push(root.bangRows(q))
      push(root.suggestionResultRows(q))
      push(root.webFallbackRows(q))
    }

    // A view's rows arrive ranked and bounded by lib/Views.js, the menu's in
    // the order of the tree.
    if (!view && parsed.filter !== "menu") next = root.globallyRank(next, parsed.text)
    root.rows = next

    displayModel.clear()
    for (var j = 0; j < next.length; j++) {
      var r = next[j]
      displayModel.append({
        rowIndex: j,
        rowTitle: r.title,
        rowSubtitle: r.subtitle,
        rowAccessory: r.accessory,
        rowIcon: r.icon,
        rowIconFont: r.iconFont,
        rowImage: r.image,
        rowMono: r.mono,
        rowSection: root.resultSection(r),
        rowState: (r.payload && r.payload.stateId) ? r.payload.stateId : "",
        selectable: r.kind !== "noop"
      })
    }

    // A deliberate cursor is restored by key, so an async refresh cannot move
    // it. Everything else follows the top row on every single rebuild: a key
    // that outlives the query it was built for — the web-search fallback, a
    // suggestion still on screen while its replacement is in flight — must
    // never inherit the cursor and turn the next Enter into a web search.
    var restored = root.pinnedKey ? root.indexOfKey(root.pinnedKey) : -1
    if (root.pinnedKey && restored < 0) root.pinnedKey = ""
    root.selectedIndex = restored >= 0 ? restored : root.firstSelectableIndex()
    root.cursorActive = next.length > 0
    root.schedulePreview()
    pointerGate.reset()
    Qt.callLater(function() {
      if (displayModel.count > 0) resultList.positionViewAtIndex(root.selectedIndex, ListView.Contain)
    })
  }

  function selectedRowKey() {
    var r = root.rows[root.selectedIndex]
    return r ? r.key : ""
  }

  function indexOfKey(key) {
    for (var i = 0; i < root.rows.length; i++) if (root.rows[i].key === key) return i
    return -1
  }

  function firstSelectableIndex() {
    return Query.firstSelectableIndex(root.rows, root.query)
  }

  function selectedRow() {
    return root.rows[root.selectedIndex] || null
  }

  // Only a pointer that actually moved may move the cursor, and not while the
  // keyboard is still mid-thought. The card animates its height as rows
  // arrive, so a pointer resting anywhere over the list has rows sliding under
  // it on every keystroke; hover winning that race is how "stea" ends up
  // selecting a web suggestion instead of Steam.
  function selectFromPointer(index, item, mouse) {
    if (typingGuard.running) return
    if (!root.rows[index] || root.rows[index].kind === "noop") return
    if (!pointerGate.moved(item, mouse)) return
    root.cursorActive = true
    root.selectedIndex = index
    root.pinnedKey = root.selectedRowKey()
    root.armedKey = ""
  }

  // Steps over "noop" rows (hints, reminder listings) so the cursor only ever
  // rests somewhere Enter means something.
  function select(delta) {
    var count = root.rows.length
    if (count === 0) return
    var index = root.selectedIndex
    for (var step = 0; step < count; step++) {
      index = (index + delta + count) % count
      if (root.rows[index] && root.rows[index].kind !== "noop") break
    }
    root.selectedIndex = index
    root.pinnedKey = root.selectedRowKey()
    root.cursorActive = true
    root.armedKey = ""
    pointerGate.reset()
    resultList.positionViewAtIndex(index, ListView.Contain)
  }

  function selectPage(delta) {
    var count = root.rows.length
    if (count === 0) return
    var visible = Math.max(1, Math.floor(resultList.height / root.rowHeight))
    var target = Math.max(0, Math.min(count - 1, root.selectedIndex + delta * visible))
    function nearest(step) {
      for (var i = target; i >= 0 && i < count; i += step)
        if (!root.rows[i] || root.rows[i].kind !== "noop") return i
      return -1
    }
    // A hint at either end of the list (tldr's header) would otherwise end
    // a jump on a row Enter ignores, so the search turns around instead.
    var index = nearest(delta > 0 ? 1 : -1)
    if (index < 0) index = nearest(delta > 0 ? -1 : 1)
    if (index < 0) index = target
    root.selectedIndex = index
    root.pinnedKey = root.selectedRowKey()
    root.cursorActive = true
    root.armedKey = ""
    pointerGate.reset()
    resultList.positionViewAtIndex(index, ListView.Contain)
  }

  function openUrl(url) {
    if (!url) return
    Util.execArgv(["omarchy-launch-browser", String(url)])
  }

  // The helper resolves the link, so QML does no network. The URI goes straight
  // to the desktop client: xdg-open gets intercepted by the browser's
  // scheme-handler prompt instead of reaching it.
  function openSpotifyJam(url) {
    jamProc.running = false
    root.startHelper(jamProc, ["spotify-jam", String(url)])
  }

  HelperProcess {
    id: jamProc
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        var uri = ""
        try {
          var parsed = JSON.parse(text)
          if (parsed.ok && typeof parsed.uri === "string") uri = parsed.uri
        } catch (e) { uri = "" }
        if (uri) Util.execArgv(["uwsm-app", "--", "spotify", "--uri=" + uri])
        else console.warn("spotlight: spotify-jam could not resolve the link")
      }
    }
  }

  function openHeldTerminal(argv, holdIf) {
    var hold = holdIf === undefined ? [] : ["--hold-if", String(holdIf)]
    Util.execArgv(["omarchy-launch-terminal", "bash",
      root.pluginFolder + "/bin/spotlight-hold.bash"].concat(hold, argv))
  }

  function runViewAction(step) {
    if (!step) return
    root.dismiss()
    if (step.copy !== undefined) root.copyText(step.copy)
    else if (step.url) root.openUrl(step.url)
    else if (step.path) root.openPath(step.path)
    else if (step.terminal) root.openHeldTerminal(step.terminal, step.holdIf)
    else if (step.argv) Util.execArgv(step.argv)
  }

  function openPath(path) {
    var target = String(path || "")
    if (!target) {
      console.warn("spotlight: refusing to open an empty path")
      return
    }
    openProcessComponent.createObject(root, {
      target: target,
      // The desktop handler inherits these descriptors and can write after gio exits.
      command: ["/bin/sh", "-c", 'exec gio open -- "$1" </dev/null >/dev/null 2>&1', "sh", target]
    })
  }

  function openContainingFolder(path, fallbackDir) {
    var target = String(path || "")
    var dir = String(fallbackDir || "")
    if (!target) {
      root.openPath(dir)
      return
    }
    var clean = target.replace(/\/+$/, "")
    if (!dir) dir = clean.replace(/\/[^/]*$/, "") || "/"
    if (!clean || clean.charAt(0) !== "/") {
      root.openPath(dir)
      return
    }
    var uri = ""
    try {
      uri = "file://" + clean.split("/").map(encodeURIComponent).join("/")
    } catch (e) {
      root.openPath(dir)
      return
    }
    openProcessComponent.createObject(root, {
      target: dir,
      // ShowItems opens the containing folder and focuses the item; fall back
      // to gio open on the folder when no FileManager1 service is available.
      command: ["/bin/sh", "-c",
        'busctl --user --timeout=3s call org.freedesktop.FileManager1 /org/freedesktop/FileManager1 org.freedesktop.FileManager1 ShowItems ass 1 "$1" "" </dev/null >/dev/null 2>&1 || exec gio open -- "$2" </dev/null >/dev/null 2>&1',
        "sh", uri, dir]
    })
  }

  // A folder copies as its own path, not its parent's.
  function copyPathTarget() {
    var r = root.selectedRow()
    return (r && r.resultType === "file" && r.payload && r.payload.path)
      ? String(r.payload.path) : ""
  }

  function copySelectedPath() {
    var path = root.copyPathTarget()
    if (path === "") return
    root.dismiss()
    root.copyText(path)
  }

  // With no deliberate cursor the intent is always "the best row for what I
  // typed", and resolving that at the keystroke closes the window between a
  // rebuild landing and the cursor settling onto it.
  function targetIndex() {
    return root.pinnedKey ? root.selectedIndex : root.firstSelectableIndex()
  }

  function activateSelection(secondary) {
    var index = root.targetIndex()
    // The armed row can leave the list between the two presses. The second one
    // was meant for it, not for whatever took its place.
    if (root.armedKey && (!root.rows[index] || root.rows[index].key !== root.armedKey)) {
      root.armedKey = ""
      return
    }
    root.activate(index, secondary)
  }

  // The switch moves immediately and the probe confirms it after the detached
  // command has had time to finish.
  function flipToggle(r) {
    var id = r.payload.stateId
    var on = root.toggleStates[id] === true
    var argv = r.payload.argv
    if (!Array.isArray(argv) || argv.length === 0) return
    Util.execArgv(argv)
    var next = ({})
    for (var k in root.toggleStates) next[k] = root.toggleStates[k]
    next[id] = !on
    root.toggleStates = next
    toggleReconcile.restart()
  }

  function activate(index, secondary) {
    var r = root.rows[index]
    if (!r || r.kind === "noop") return
    if (r.kind === "currency-wait") {
      if (!secondary && root.currencySession.target)
        root.pendingCurrency = { query: root.query, key: root.currencySession.target.key }
      return
    }

    // Rows marked confirm take a second Enter. None of them has a secondary
    // action, so Shift+Enter has to confirm as well.
    if (r.confirm && root.armedKey !== r.key) {
      root.armedKey = r.key
      // Pinned, so a rebuild cannot slide another row under the second press.
      root.selectedIndex = index
      root.pinnedKey = r.key
      return
    }
    root.armedKey = ""
    if (!secondary) root.bumpUsage(r)

    if (Query.isView(r.kind)) {
      root.runViewAction(Views.action(r.kind, r.payload, secondary))
      return
    }

    switch (r.kind) {
    case "ai":
      root.startAi()
      break
    case "view":
      root.completeView(r)
      break

    case "app":
      root.dismiss()
      root.launchApp(r.payload.appId, r.payload.name)
      break

    case "shell":
      // A toggle row keeps the panel open: its switch is the only feedback the
      // press produces, and closing over it would hide exactly that.
      if (r.payload.stateId && root.toggleStates[r.payload.stateId] !== undefined) {
        root.flipToggle(r)
        break
      }
      root.dismiss()
      // execArgv, not execDetached: the catalogue holds argv vectors rather
      // than command lines, so nothing here is ever re-tokenized by a shell.
      if (Array.isArray(r.payload.argv) && r.payload.argv.length > 0)
        Util.execArgv(r.payload.argv)
      break

    case "url":
      root.dismiss()
      root.openUrl(r.payload.url)
      break

    case "appearance-menu":
      root.dismiss()
      Util.execArgv(root.helperArgv(["open-appearance-menu", r.payload.id]))
      break

    case "menu-route":
      root.dismiss()
      pluginSummonProc.running = false
      pluginSummonProc.command = root.helperArgv(["open-menu-route", r.payload.id])
      pluginSummonProc.running = true
      break

    case "spotifyjam":
      root.dismiss()
      root.openSpotifyJam(r.payload.url)
      break

    case "summon":
      root.dismiss()
      pluginSummonProc.running = false
      pluginSummonProc.command = root.helperArgv(["summon-plugin", r.payload.id])
      pluginSummonProc.running = true
      break

    case "copy":
      root.dismiss()
      // Shift+Enter, on rows that offer it, puts the text on a terminal prompt
      // unexecuted, so it can still be edited.
      if (secondary && r.secondaryLabel) root.openPrefilledTerminal(String(r.payload.text || ""))
      else root.copyText(String(r.payload.text || ""))
      break

    case "clipcopy":
      root.dismiss()
      clipCopyProc.running = false
      clipCopyProc.stdinEnabled = true
      clipCopyProc.command = root.helperArgv(["clipboard-copy", r.payload.token])
      clipCopyProc.running = true
      clipCopyProc.write(r.payload.key)
      clipCopyProc.stdinEnabled = false
      break

    case "reminder":
      root.dismiss()
      Util.execArgv(["omarchy-reminder", String(r.payload.minutes), String(r.payload.message || "")])
      break

    case "event":
      root.dismiss()
      if (secondary) root.saveIcs(r.payload)
      else root.openUrl("https://calendar.google.com/calendar/render?action=TEMPLATE"
        + "&text=" + encodeURIComponent(r.payload.title)
        + "&dates=" + r.payload.start + "/" + r.payload.end)
      break

    case "window":
      root.dismiss()
      try {
        if (secondary) r.payload.toplevel.close()
        else r.payload.toplevel.activate()
      } catch (e) {
        console.warn("spotlight: window action failed:", e)
      }
      break

    case "file":
      root.dismiss()
      if (secondary) root.openContainingFolder(r.payload.path, r.payload.dir)
      else root.openPath(r.payload.path)
      break

    case "spotlight-settings":
      // The GUI is the settings surface; the file stays one keystroke away for
      // whatever it does not cover.
      if (secondary) root.editSettingsFile()
      else root.showSettingsPanel()
      break

    case "spotlight-plugin":
      root.dismiss()
      root.openPath(root.pluginFolder)
      break

    case "spotlight-tour":
      root.showTour(0, false)
      break

    case "spotlight-data":
      root.dismiss()
      root.openDataFolder()
      break
    }
  }

  // The .ics path in ~/Downloads is predictable, which is the whole problem
  // with writing one: a shell redirect follows whatever symlink is already
  // sitting at that name, so anything able to drop a file in ~/Downloads first
  // picks the target. The helper creates the file O_EXCL|O_NOFOLLOW relative to
  // a directory descriptor it has verified it owns, so an existing name —
  // symlink or not — is stepped over rather than written through, and it
  // reports back the path it actually used.
  function saveIcs(payload) {
    var stamp = String(payload.stamp || payload.start).replace(/[^0-9TZ]/g, "").slice(0, 32)
    if (!stamp) return
    // DTSTAMP is always an instant; only the event's own bounds go date-only.
    var dateOnly = payload.allDay ? ";VALUE=DATE" : ""
    var ics = [
      "BEGIN:VCALENDAR",
      "VERSION:2.0",
      "PRODID:-//Omarchy//Spotlight//EN",
      "CALSCALE:GREGORIAN",
      "METHOD:PUBLISH",
      "BEGIN:VEVENT",
      "UID:spotlight-" + stamp + "@omarchy",
      "DTSTAMP:" + stamp,
      "DTSTART" + dateOnly + ":" + payload.start,
      "DTEND" + dateOnly + ":" + payload.end,
      "SUMMARY:" + String(payload.title).replace(/([,;\\])/g, "\\$1").slice(0, 400),
      "END:VEVENT",
      "END:VCALENDAR",
      ""
    ].join("\r\n")

    icsProc.running = false
    icsProc.stdinEnabled = true
    icsProc.command = root.helperArgv(["write-ics", stamp])
    icsProc.running = true
    icsProc.write(ics)
    icsProc.stdinEnabled = false
  }

  function loadSuggestions(raw, forQuery) {
    if (forQuery !== String(root.query || "").trim()) return
    if (root.currencyQuery(Query.parse(forQuery).text)) return
    var reply = root.helperReply(raw)
    var list = (reply && Array.isArray(reply.suggestions)) ? reply.suggestions : []
    var limit = Util.clamp(root.settings.maxSuggestions, 0, 8)
    var lower = forQuery.toLowerCase()
    var out = []
    var seen = Object.create(null)
    for (var i = 0; i < list.length && out.length < limit; i++) {
      var text = String(list[i] || "").trim()
      if (!text) continue
      var k = text.toLowerCase()
      if (k === lower || seen[k]) continue
      seen[k] = true
      out.push(text)
    }
    root.suggestionRows = out
    root.suggestionFor = forQuery
    root.rebuild()
  }

  function fileSearchTarget(q) {
    var s = String(q || "").trim()
    var parsed = Query.parse(s)
    if (parsed.filter === "file")
      return parsed.empty ? null : { pattern: parsed.text, dir: root.home, explicit: true }
    if (parsed.filter) return null
    if (/^~\//.test(s) || /^\//.test(s)) {
      var slash = s.lastIndexOf("/")
      var dir = s.slice(0, slash + 1).replace(/^~/, root.home)
      var pattern = s.slice(slash + 1)
      return { pattern: pattern || ".", dir: dir, explicit: false }
    }
    // With no keyword and no path, files are still one provider among many —
    // that is the whole point of fileSearchAlways — so this match is neither
    // explicit (it does not scope the results to files only) nor treated like
    // one for the web-suggestions guard below (it did not ask for files, it
    // just also got them).
    if (root.settings.fileSearchAlways && s.length >= 2) {
      return { pattern: s, dir: root.home, explicit: false, implicit: true }
    }
    return null
  }

  function loadFiles(raw, forQuery) {
    if (forQuery !== String(root.query || "").trim()) return
    var reply = root.helperReply(raw)
    var list = (reply && Array.isArray(reply.files)) ? reply.files : []
    var target = root.fileSearchTarget(forQuery)
    var candidates = []
    for (var i = 0; i < list.length; i++) {
      var f = list[i]
      if (!f || !f.path) continue
      candidates.push({
        id: String(f.id || ""),
        path: String(f.path),
        name: String(f.name || ""),
        dir: String(f.dir || "/"),
        isDir: f.isDir === true
      })
    }
    // Apply the helper's character cutoff before its term cutoff so ranking
    // uses exactly the portion of the pattern fd filtered on.
    var ranked = target
      ? FileRank.rank(candidates, target.pattern.slice(0, root.filePatternChars), target.dir, root.fileMaxTerms)
      : candidates
    var out = ranked.slice(0, root.maxFileRows)
    root.fileRows = out
    root.fileFor = forQuery
    root.rebuild()
  }

  function loadReminders(raw) {
    var reply = root.helperReply(raw)
    var list = (reply && Array.isArray(reply.reminders)) ? reply.reminders : []
    var out = []
    for (var i = 0; i < list.length && out.length < root.maxReminderRows; i++) {
      var r = list[i]
      if (!r) continue
      out.push({
        label: String(r.label || ""),
        remaining: String(r.remaining || ""),
        atTime: String(r.atTime || "")
      })
    }
    root.reminderRows = out
    if (root.opened) root.rebuild()
  }

  function loadClipboard(raw, forQuery) {
    if (!root.opened || forQuery !== String(root.query || "").trim()) return
    var reply = root.helperReply(raw)
    var list = reply && Preview.validClipboardId(reply.key) && Array.isArray(reply.items) ? reply.items : []
    var out = []
    for (var i = 0; i < list.length; i++) {
      var item = list[i]
      if (!item || typeof item.title !== "string" || !item.title || !Preview.validClipboardId(item.token)) continue
      out.push({ index: Util.clamp(item.index, 0, 1000), title: item.title,
                 token: item.token, key: reply.key })
    }
    root.clipboardRows = out
    root.clipboardFor = forQuery
    root.rebuild()
  }

  function loadTldr(raw, forQuery) {
    if (forQuery !== String(root.query || "").trim()) return
    root.tldrPage = root.helperReply(raw)
    if (root.opened) root.rebuild()
  }

  function syncView(filter) {
    var name = root.opened && Query.isView(filter) ? filter : ""
    if (name !== root.viewName) root.resetView(name)
  }

  // Every view change goes through here. Each run carries its own view and
  // generation, so a cancelled run that still finishes is ignored and the next
  // run never waits for it.
  function resetView(name) {
    var proc = root.viewProcess
    root.viewProcess = null
    if (proc) proc.running = false
    root.viewName = name
    root.viewGeneration++
    root.viewRows = []
    root.viewPartial = false
    root.viewState = name ? "loading" : "idle"
    if (!name || !root.opened) return
    proc = viewProcessComponent.createObject(root, {
      forView: name, forGeneration: root.viewGeneration,
      command: root.helperArgv([Query.viewDetails(name).command || name])
    })
    if (!proc) {
      root.finishView("", name, root.viewGeneration)
      return
    }
    root.viewProcess = proc
    proc.running = true
  }

  function finishView(raw, name, generation) {
    if (!root.opened || root.viewName !== name || root.viewGeneration !== generation) return
    var field = Query.viewDetails(name).field
    var reply = root.helperReply(raw)
    if (!reply || !Array.isArray(reply[field])) {
      root.viewRows = []
      root.viewState = "error"
    } else {
      root.viewRows = reply[field].slice(0, root.maxViewEntries)
      root.viewState = "ready"
      root.viewPartial = reply.partial === true
    }
    root.rebuild()
  }

  // Reserve the pane while results arrive; rows without a rich preview show
  // their name and description without changing the column layout.
  property var preview: null
  // { key, state, reply } for the selected row's helper call. Only the one
  // selected row's data is held — a clipboard entry in particular is dropped
  // as soon as the cursor leaves it.
  property var previewData: null
  property bool previewQueued: false
  property var previewProcess: null
  property var fileReveal: null
  readonly property string previewFilePath: {
    var row = root.opened && root.previewShown && root.cursorActive && !root.folderPath
      ? root.selectedRow() : null
    return row && row.kind === "file" && row.payload ? row.payload.path : ""
  }
  onPreviewFilePathChanged: root.clearFileReveal()

  function revealSelectedFile() {
    var path = root.previewFilePath
    var data = root.previewData
    if (!path || !data || data.key !== "file:" + path || data.state !== "ready") return false
    var identity = Preview.fileRevealIdentity(data.reply)
    if (!identity) return false
    root.fileReveal = { path: path, identity: identity }
    root.updatePreview()
    return true
  }

  function clearFileReveal() {
    if (!root.fileReveal) return
    root.fileReveal = null
    root.cancelPreviewRequest()
    root.previewData = null
    root.preview = null
    root.schedulePreview()
  }
  readonly property bool previewShown: panel.visible && root.settings.previewPane !== false
    && !root.aiActive && panel.width >= Style.space(960)

  function schedulePreview() {
    if (root.previewQueued) return
    root.previewQueued = true
    Qt.callLater(function() {
      root.previewQueued = false
      root.updatePreview()
    })
  }

  function previewContext() {
    return { defaultCurrency: root.settings.defaultCurrency,
             currencyRates: root.settings.currencyRates !== false,
             formatNumber: Units.formatNumber, fileReveal: root.fileReveal }
  }

  // Window rows carry the Wayland handle; where it sits comes from Hyprland
  // when the pane asks, not on every keystroke that ranks windows.
  function windowPreviewRow(r) {
    var t = r.payload ? r.payload.toplevel : null
    var extra = { toplevel: t, appId: r.subtitle }
    try {
      var values = Hyprland.toplevels.values || []
      for (var i = 0; i < values.length; i++) {
        if (values[i].wayland !== t) continue
        var ipc = values[i].lastIpcObject || {}
        var ws = values[i].workspace
        extra.workspace = ws ? String(ws.name || ws.id || "") : ""
        extra.monitor = ws && ws.monitor ? String(ws.monitor.name || "") : ""
        var flags = []
        if (ipc.floating) flags.push("Floating")
        if (ipc.fullscreen) flags.push("Fullscreen")
        if (ipc.pinned) flags.push("Pinned")
        if (ipc.size && ipc.size.length === 2) flags.push(ipc.size[0] + " × " + ipc.size[1])
        extra.state = flags.join(" · ")
        break
      }
    } catch (e) {
    }
    var copy = {}
    for (var k in r) copy[k] = r[k]
    copy.payload = extra
    return copy
  }

  function updatePreview() {
    if (!root.opened) return
    if (!root.previewShown) {
      root.preview = null
      root.previewData = null
      root.cancelPreviewRequest()
      return
    }
    var r = root.cursorActive ? root.selectedRow() : null
    if (r && r.kind === "window") r = root.windowPreviewRow(r)
    var ctx = root.previewContext()
    var need = r ? Preview.need(r, ctx) : null
    if (!need) {
      root.previewData = null
      root.cancelPreviewRequest()
    } else if (!root.previewData || root.previewData.key !== need.key) {
      root.cancelPreviewRequest()
      root.previewData = { key: need.key, state: "loading", reply: null }
      previewDebounce.request = need
      previewDebounce.restart()
    }
    root.preview = r ? Preview.build(r, ctx, root.previewData) : null
  }

  function cancelPreviewRequest() {
    previewDebounce.stop()
    previewDebounce.request = null
    var proc = root.previewProcess
    root.previewProcess = null
    if (proc) proc.running = false
  }

  function loadPreview(raw, key, current) {
    if (!current || !root.opened || !root.previewData || root.previewData.key !== key) return
    var reply = root.helperReply(raw)
    root.previewData = { key: key, state: reply ? "ready" : "error", reply: reply }
    root.updatePreview()
  }

  // Not scheduled: on open the pane gets its space right before the first frame,
  // and a queued update would leave that frame empty.
  onPreviewShownChanged: root.updatePreview()

  function stopCurrencyProcess() {
    var proc = root.currencyProcess
    root.currencyProcess = null
    if (proc) proc.running = false
  }

  function updateCurrency() {
    var parsed = Query.parse(root.query)
    var target = root.opened && (!parsed.filter || parsed.filter === "unit")
      && !Units.convert(parsed.text) ? root.currencyQuery(parsed.text) : null
    var generation = root.currencySession.generation
    var lookup = Currency.select(root.currencySession, target, Date.now())
    if (generation !== root.currencySession.generation) root.stopCurrencyProcess()
    currencyDebounce.stop()
    if (lookup) currencyDebounce.restart()
  }

  function loadCurrency(raw, request) {
    if (!root.opened) return
    if (!Currency.accept(root.currencySession, request, root.helperReply(raw), Date.now())) return
    if (Currency.select(root.currencySession, root.currencySession.target, Date.now()))
      currencyDebounce.restart()
    root.rebuild()
    var pending = root.pendingCurrency
    if (!pending || pending.query !== root.query || !root.currencySession.target
        || pending.key !== root.currencySession.target.key) return
    var index = root.indexOfKey("currency")
    if (index >= 0 && root.rows[index].kind === "copy") {
      root.pendingCurrency = null
      root.activate(index, false)
    } else if (!currencyDebounce.running) root.pendingCurrency = null
  }

  // Query changes fan out to the async providers on a short debounce so a
  // fast typist does not spawn a process per keystroke.
  onQueryChanged: {
    root.clearFileReveal()
    root.resetFolders()
    if (root.query !== root.aiQuery) root.aiActive = false
    root.armedKey = ""
    root.pendingCurrency = null
    // A new query invalidates a deliberate cursor: the row it named may not
    // even be in the list any more.
    root.pinnedKey = ""
    typingGuard.restart()

    var q = String(root.query || "").trim()
    // Clearing the search dismisses the saved answer as well as the panel.
    if (!q && root.aiQuery !== "") root.stopAi()
    var parsed = Query.parse(q)
    root.updateCurrency()

    root.syncView(parsed.filter)

    // The clipboard list is fetched while a clipboard query is on screen and
    // dropped the moment it is not, so the titles are resident for the length
    // of the query rather than the length of the session.
    root.clipboardRows = []
    root.clipboardFor = ""
    if (root.clipboardSearchTarget(q)) {
      clipboardDebounce.forQuery = q
      clipboardDebounce.restart()
    } else clipboardDebounce.stop()

    root.tldrPage = null
    if (parsed.filter === "tldr" && parsed.text) {
      tldrDebounce.forQuery = q
      tldrDebounce.text = parsed.text
      tldrDebounce.restart()
    } else tldrDebounce.stop()

    var target = root.settings.fileSearch ? root.fileSearchTarget(q) : null
    if (target && target.pattern.length >= 1) {
      fileDebounce.pattern = target.pattern
      fileDebounce.dir = target.dir
      fileDebounce.forQuery = q
      fileDebounce.restart()
    } else {
      fileDebounce.stop()
      if (root.fileRows.length > 0) { root.fileRows = []; root.fileFor = "" }
    }

    // A fileSearchAlways match is passive — the query never asked for files,
    // it just also got them — so unlike an explicit "f " prefix or a typed
    // path, it must not be the thing that silences web suggestions too.
    var suggestionText = parsed.filter === "web" ? parsed.text : q
    var fileSuggestGuard = root.fileSearchTarget(q)
    var wantSuggestions = root.settings.webSuggestions && suggestionText.length >= 2
      && (!parsed.filter || parsed.filter === "web")
      && !Web.detectUrl(suggestionText) && !Web.bang(suggestionText) && !Calc.evaluate(suggestionText)
      && !root.currencyQuery(suggestionText)
      && !NaturalTime.isReminderQuery(suggestionText) && !NaturalTime.isEventQuery(suggestionText)
      && !(fileSuggestGuard && !fileSuggestGuard.implicit)
    if (wantSuggestions) {
      suggestDebounce.forQuery = q
      suggestDebounce.pattern = suggestionText
      suggestDebounce.restart()
      // Suggestions go stale the moment the query stops being a continuation
      // of the one that fetched them. Keeping the ones the new query still
      // narrows is what stops the list collapsing on every keystroke; dropping
      // the rest is what stops "stea" offering what "ste" asked for.
      if (root.suggestionFor && q.indexOf(root.suggestionFor) !== 0) {
        root.suggestionRows = []
        root.suggestionFor = ""
      }
    } else {
      suggestDebounce.stop()
      if (root.suggestionRows.length > 0) { root.suggestionRows = []; root.suggestionFor = "" }
    }

    // Last, so the rows show the caches this pass just invalidated rather than
    // the ones it is about to.
    root.rebuild()
  }

  // A keystroke owns the cursor for a moment afterwards: long enough to cover
  // async results and the hover events they generate under a stationary
  // pointer, short enough that reaching for the mouse
  // straight after typing still works.
  Timer {
    id: typingGuard
    interval: 400
  }

  Timer {
    id: currencyDebounce
    interval: 250
    onTriggered: {
      if (!root.opened) return
      var request = Currency.begin(root.currencySession)
      if (!request) return
      var proc = currencyProcessComponent.createObject(root, {
        request: request, cachedOnly: !root.settings.currencyRates
      })
      if (!proc) {
        root.loadCurrency("", request)
        return
      }
      root.currencyProcess = proc
      proc.running = true
    }
  }

  // Each run owns an immutable request token. A cancelled process can finish
  // collecting stdout after a replacement starts without adopting its token.
  Component {
    id: currencyProcessComponent
    Process {
      id: currencyRun
      required property var request
      required property bool cachedOnly
      property bool delivered: false
      command: root.helperArgv(cachedOnly
        ? ["currency-rate", "--cached-only", request.base, request.quote]
        : ["currency-rate", request.base, request.quote])
      stdout: StdioCollector {
        waitForEnd: true
        onStreamFinished: {
          currencyRun.delivered = true
          root.loadCurrency(text, currencyRun.request)
        }
      }
      onExited: {
        Qt.callLater(function() {
          if (!currencyRun.delivered) root.loadCurrency("", currencyRun.request)
          if (root.currencyProcess === currencyRun) root.currencyProcess = null
          currencyRun.destroy()
        })
      }
    }
  }

  // Arrowing through a list should not start a helper per row passed over.
  Timer {
    id: previewDebounce
    interval: 120
    property var request: null
    onTriggered: {
      var next = request
      request = null
      if (!root.opened || !next) return
      var proc = previewProcessComponent.createObject(root, { key: next.key, args: next.args })
      if (!proc) {
        root.loadPreview("", next.key, true)
        return
      }
      root.previewProcess = proc
      proc.stdinEnabled = !!next.stdin
      proc.running = true
      if (next.stdin) {
        proc.write(next.stdin)
        proc.stdinEnabled = false
      }
    }
  }

  // Each run carries its own key, so a cancelled run that still finishes
  // collecting stdout cannot land on the row selected after it.
  Component {
    id: previewProcessComponent
    Process {
      id: previewRun
      required property string key
      required property var args
      property bool delivered: false
      command: root.helperArgv(args)
      stdout: StdioCollector {
        waitForEnd: true
        onStreamFinished: {
          previewRun.delivered = true
          root.loadPreview(text, previewRun.key, root.previewProcess === previewRun)
        }
      }
      onExited: {
        Qt.callLater(function() {
          if (!previewRun.delivered) root.loadPreview("", previewRun.key, root.previewProcess === previewRun)
          if (root.previewProcess === previewRun) root.previewProcess = null
          previewRun.destroy()
        })
      }
    }
  }

  Timer {
    id: suggestDebounce
    interval: 220
    property string forQuery: ""
    property string pattern: ""
    onTriggered: {
      suggestProc.running = false
      suggestProc.forQuery = suggestDebounce.forQuery
      root.startHelper(suggestProc, ["suggest", suggestDebounce.pattern, root.settings.searchEngine || "g"])
    }
  }

  // The helper builds the endpoint itself and reads it under a byte ceiling
  // and timeout, so neither a slow endpoint nor an oversized response can fill
  // the shell process.
  HelperProcess {
    id: suggestProc
    property string forQuery: ""
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.loadSuggestions(text, suggestProc.forQuery)
    }
  }

  Timer {
    id: fileDebounce
    interval: 160
    property string pattern: ""
    property string dir: ""
    property string forQuery: ""
    onTriggered: {
      fileProc.running = false
      fileProc.forQuery = fileDebounce.forQuery
      root.startHelper(fileProc, ["files", fileDebounce.dir, fileDebounce.pattern])
    }
  }

  // fd is bounded by --max-results, but a result count is not a time bound:
  // a deep or slow tree can keep it walking long after the query is stale.
  // The helper holds an independent wall-clock deadline over it and tears the
  // whole process group down when it expires.
  HelperProcess {
    id: fileProc
    property string forQuery: ""
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.loadFiles(text, fileProc.forQuery)
    }
  }

  Timer {
    id: clipboardDebounce
    interval: 160
    property string forQuery: ""
    onTriggered: {
      clipboardProc.running = false
      clipboardProc.forQuery = clipboardDebounce.forQuery
      clipboardProc.command = root.helperArgv(["read-clipboard"])
      clipboardProc.running = true
    }
  }

  Process {
    id: clipboardProc
    property string forQuery: ""
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.loadClipboard(text, clipboardProc.forQuery)
    }
  }

  Timer {
    id: tldrDebounce
    interval: 160
    property string text: ""
    property string forQuery: ""
    onTriggered: {
      tldrProc.running = false
      tldrProc.forQuery = tldrDebounce.forQuery
      root.startHelper(tldrProc, ["tldr", tldrDebounce.text])
    }
  }

  HelperProcess {
    id: tldrProc
    property string forQuery: ""
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.loadTldr(text, tldrProc.forQuery)
    }
  }

  // One process per view run, the same shape as the currency lookup: a
  // cancelled run may still finish collecting stdout, and its own token keeps
  // that from landing on a newer view.
  Component {
    id: viewProcessComponent
    Process {
      id: viewRun
      required property string forView
      required property int forGeneration
      property bool delivered: false
      stdout: StdioCollector {
        waitForEnd: true
        onStreamFinished: {
          viewRun.delivered = true
          root.finishView(text, viewRun.forView, viewRun.forGeneration)
        }
      }
      // ponytail: nothing retries a run that never starts or never exits; its
      // view stays on "Loading…" until the filter changes. Every helper call
      // needs python3, so a missing interpreter is not handled here alone.
      onExited: {
        Qt.callLater(function() {
          if (!viewRun.delivered) root.finishView("", viewRun.forView, viewRun.forGeneration)
          if (root.viewProcess === viewRun) root.viewProcess = null
          viewRun.destroy()
        })
      }
    }
  }

  Component {
    id: aiProcessComponent
    Process {
      id: aiRun
      required property int generation
      property bool delivered: false
      stdout: SplitParser {
        onRead: function(line) {
          if (root.handleAiLine(line, aiRun.generation)) aiRun.delivered = true
        }
      }
      onExited: Qt.callLater(function() {
        if (!aiRun.delivered && root.aiBusy && aiRun.generation === root.aiGeneration)
          root.failAi("AI stopped before returning an answer")
        if (root.aiProcess === aiRun) root.aiProcess = null
        aiRun.destroy()
      })
    }
  }

  Process { id: clipCopyProc }

  Process {
    id: remindersProc
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.loadReminders(text)
    }
  }

  Process {
    id: toggleStatesProc
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.loadToggleStates(text)
    }
  }

  // One late confirmation pass, not a poll. Night Light's cold start retries
  // for up to two seconds, so probing earlier can capture an intermediate state.
  Timer {
    id: toggleReconcile
    interval: 2500
    onTriggered: root.refreshToggleStates()
  }

  Process {
    id: settingsProc
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.finishSettingsRead(text)
    }
  }

  Process {
    id: aiModelsProc
    // A helper that never started sends no reply, so nothing else settles it.
    onRunningChanged: if (!running) root.aiModelsLoading = false
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        var reply = root.helperReply(text)
        root.aiModelsLoading = false
        if (!reply || reply.provider !== "opencode" || !reply.models) return
        var models = Object.assign({}, root.aiModels)
        models.opencode = reply.models
        root.aiModels = models
      }
    }
  }

  Process {
    id: hidesProc
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.loadHides(text)
    }
  }

  Process {
    id: menuCommandsProc
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.loadMenuCommands(text)
    }
  }

  Process {
    id: pluginsProc
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.loadPluginCommands(text)
    }
  }

  Process {
    id: pluginSummonProc
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        if (!root.helperReply(text))
          Util.execArgv(["notify-send", "Spotlight could not open that",
            root.helperError(text) || "The shell did not confirm the launch."])
      }
    }
  }

  Process {
    id: usageReadProc
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.loadUsage(text)
    }
  }

  Process {
    id: usageWriteProc
    onExited: root.flushUsage()
  }

  Process {
    id: icsProc
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        var reply = root.helperReply(text)
        if (reply && reply.path) root.openPath(reply.path)
      }
    }
  }

  Component {
    id: openProcessComponent
    Process {
      id: openRun
      required property string target
      running: true
      onExited: function(exitCode) {
        if (exitCode !== 0)
          console.warn("spotlight: gio open failed for", target, "with exit code", exitCode)
        openRun.destroy()
      }
    }
  }

  Process {
    id: maintenanceProc
    property string action: ""
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        var reply = root.helperReply(text)
        if (!reply) return
        if (maintenanceProc.action === "settings" && reply.path)
          Util.execArgv(["omarchy", "launch", "editor", String(reply.path)])
        else if (maintenanceProc.action === "data" && reply.path)
          root.openPath(reply.path)
        else if (maintenanceProc.action === "reset" && reply.reset === true) {
          root.usage = Frecency.emptyStore()
          settingsPanel.resetDone = true
        }
      }
    }
  }

  // Separate from maintenanceProc: a failed write must surface as an error
  // state instead of being swallowed, and a settings write must never cancel
  // an in-flight binding write.
  Process {
    id: bindingProc
    property string action: ""
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        var reply = root.helperReply(text)
        if (bindingProc.action === "read") {
          root.loadBinding(reply)
        } else if (!reply) {
          root.bindingState = "error"
        } else {
          bindingReloadProc.action = bindingProc.action
          bindingReloadProc.command = ["hyprctl", "reload"]
          bindingReloadProc.running = true
        }
      }
    }
  }

  Process {
    id: bindingReloadProc
    property string action: ""
    onExited: function(exitCode) {
      root.bindingState = exitCode === 0
        ? (bindingReloadProc.action === "write" ? "ok" : "reverted")
        : "reloadError"
      root.readBinding()
    }
  }

  // Coalesce nearby edits; closing the panel flushes immediately.
  Timer {
    id: settingsWriteDebounce
    interval: 300
    onTriggered: root.flushSettings()
  }

  Process {
    id: settingsWriteProc
    // A helper that never started sends no reply, so nothing else settles it.
    onRunningChanged: if (!running && Object.keys(root.settingsWrites.active).length) {
      root.completeSettingsWrite("")
    }
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.completeSettingsWrite(text)
    }
  }

  Component.onCompleted: {
    if (root.appLibrary) root.appLibrary.refreshIcons()
    root.refreshSettings()
    root.refreshUsage()
  }

  // Unloading the plugin must not leave a reader behind. Each helper run has
  // its own deadline as a backstop, but the processes are terminated here so
  // teardown does not depend on one.
  Component.onDestruction: {
    root.stopAi()
    root.stopQueryWork()
    jamProc.running = false
    clipCopyProc.running = false
    remindersProc.running = false
    toggleStatesProc.running = false
    settingsProc.running = false
    hidesProc.running = false
    menuCommandsProc.running = false
    pluginsProc.running = false
    pluginSummonProc.running = false
    usageReadProc.running = false
    usageWriteProc.running = false
    icsProc.running = false
    maintenanceProc.running = false
    bindingProc.running = false
    bindingReloadProc.running = false
    settingsWriteDebounce.stop()
    settingsWriteProc.running = false
    aiModelsProc.running = false
  }

  Connections {
    target: root.appLibrary
    function onAppsChanged() { if (root.opened) root.rebuild() }
  }

  ListModel { id: displayModel }

  // A stationary pointer must not own the selection. Without this, opening
  // Spotlight with the cursor anywhere over the list hands the highlight to
  // whatever row happens to land under it, so Enter runs the wrong thing.
  PointerMoveGate {
    id: pointerGate
    referenceItem: pointerFrame
  }

  PanelWindow {
    id: panel
    visible: root.opened || root.presentationProgress > 0 || panel.pendingBlurFrames > 0
    property bool focusPrimed: false
    anchors { top: true; bottom: true; left: true; right: true }
    color: "transparent"
    // Keep legacy omarchy-spotlight alpha-threshold rules off this surface.
    WlrLayershell.namespace: "spotlight-overlay"
    readonly property Item blurCard: root.settingsActive ? settingsPanel : root.tourActive ? tour : card
    // Clear the Wayland blur request before unmapping the layer.
    BackgroundEffect.blurRegion: root.opened ? cardBlurRegion : null
    Region {
      id: cardBlurRegion
      width: Math.max(0, Math.round(panel.blurCard.width * panel.blurCard.scale))
      height: Math.max(0, Math.round(panel.blurCard.height * panel.blurCard.scale))
      x: Math.round(panel.blurCard.x + (panel.blurCard.width - width) / 2)
      // The launcher scales from the top edge; settings and setup scale from the center.
      y: Math.round(panel.blurCard.y + (panel.blurCard === card ? 0 : (panel.blurCard.height - height) / 2))
      radius: Math.round(root.cardRadius * panel.blurCard.scale)
    }
    WlrLayershell.layer: WlrLayer.Overlay
    // Match the shell's KeyboardPanel: reacquire focus even during a fade-out,
    // then yield compositor shortcuts. Closing releases input immediately.
    WlrLayershell.keyboardFocus: !root.opened ? WlrKeyboardFocus.None
      : panel.focusPrimed ? WlrKeyboardFocus.OnDemand : WlrKeyboardFocus.Exclusive
    exclusionMode: ExclusionMode.Ignore
    mask: Region { width: root.opened ? panel.width : 0; height: root.opened ? panel.height : 0 }
    contentItem.enabled: root.opened

    property int pendingBlurFrames: 0
    function clearBlurBeforeHiding() {
      if (!panel.backingWindowVisible) return
      // One swap may already be queued; the next submits the cleared Wayland region.
      panel.pendingBlurFrames = 2
      panel.contentItem.Window.window.update()
      blurReleaseTimeout.restart()
    }
    Connections {
      target: panel.contentItem.Window.window
      enabled: panel.pendingBlurFrames > 0
      function onFrameSwapped() {
        panel.pendingBlurFrames -= 1
        if (panel.pendingBlurFrames > 0) target.update()
        else blurReleaseTimeout.stop()
      }
    }
    Timer {
      id: blurReleaseTimeout
      interval: 250
      onTriggered: panel.pendingBlurFrames = 0
    }

    Connections {
      target: root
      function onOpenedChanged() { panel.focusPrimed = false }
    }
    Timer {
      interval: 75
      running: root.opened && panel.backingWindowVisible && !panel.focusPrimed
      onTriggered: panel.focusPrimed = true
    }

    // Anything that moves focus elsewhere must dismiss the launcher, the way
    // losing focus dismisses Spotlight on macOS. With OnDemand focus no single
    // Hyprland signal covers every way focus moves, so three watchers each
    // close one gap:
    // - HyprlandFocusGrab.cleared: a click outside `windows`, or another grab
    //   starting. A keyboard movefocus (SUPER+arrow) does not revoke input from
    //   an on_demand layer surface, so the grab never sees it (Hyprland's
    //   Actions::moveFocus, hyprwm/Hyprland#8293, discussion #12663).
    // - activeToplevelChanged: what movefocus does touch.
    // - focusedWorkspaceChanged: switching to an empty workspace sets
    //   activeToplevel to null without reliably firing activeToplevelChanged,
    //   while this fires on every switch, with or without windows.
    HyprlandFocusGrab {
      // A previous grab can report cleared while the same surface reacquires focus.
      active: root.opened && panel.focusPrimed
      windows: [panel]
      onCleared: if (root.opened && panel.focusPrimed) root.dismiss()
    }

    Connections {
      target: Hyprland
      function onActiveToplevelChanged() {
        if (root.opened) root.dismiss()
      }
      function onFocusedWorkspaceChanged() {
        if (root.opened) root.dismiss()
      }
    }

    Rectangle {
      anchors.fill: parent
      color: root.scrim
      opacity: root.presentationProgress
    }

    // A screen-fixed frame for the pointer gate to measure against. The card
    // is the wrong reference: it animates its height, so rows can slide under
    // a stationary pointer during a rebuild.
    Item {
      id: pointerFrame
      anchors.fill: parent
    }

    MouseArea {
      anchors.fill: parent
      onClicked: root.dismiss()
    }

    Rectangle {
      id: card
      // Hidden items cannot hold focus, which is what keeps keystrokes away
      // from the search input while the tour or the settings panel is up.
      visible: !root.tourActive && !root.settingsActive

      readonly property int availableBodyHeight: Math.max(0, panel.height - y - Style.space(24)
        - root.searchHeight - root.footerHeight - root.hairline * 2 - root.listPadding * 2)
      readonly property int bodyHeight: Math.min(root.maxListHeight, availableBodyHeight)

      width: Math.min(Style.space(960), panel.width - Style.space(48))
      height: root.searchHeight
        + root.hairline + root.listPadding * 2 + bodyHeight
        + root.hairline + root.footerHeight
      // Keep the search field fixed while results grow and shrink below it.
      x: Style.space(24) + Math.max(0, panel.width - width - Style.space(48))
        * root.settings.horizontalPosition / 100
      y: Style.space(24) + Math.max(0, panel.height - root.maxCardHeight - Style.space(48))
        * root.settings.verticalPosition / 100

      radius: root.cardRadius
      color: root.glassBackground
      border.width: root.hairline
      border.color: root.glassBorder
      antialiasing: true

      opacity: root.presentationProgress
      scale: 0.98 + 0.02 * root.presentationProgress
      transformOrigin: Item.Top


      // Swallow clicks so they don't reach the dismiss MouseArea behind.
      MouseArea { anchors.fill: parent; onClicked: {} }

      Item {
        id: searchRow
        anchors { top: parent.top; left: parent.left; right: parent.right }
        height: root.searchHeight

        Text {
          id: searchGlyph
          text: "󰍉"
          textFormat: Text.PlainText
          color: root.foreground
          opacity: 0.5
          font.family: root.fontFamily
          font.pixelSize: root.searchFontSize
          anchors.left: parent.left
          anchors.leftMargin: root.gutter
          anchors.verticalCenter: parent.verticalCenter
        }

        TextInput {
          id: input
          anchors.left: searchGlyph.right
          anchors.leftMargin: Style.space(10)
          anchors.right: parent.right
          anchors.rightMargin: root.gutter
          anchors.verticalCenter: parent.verticalCenter

          color: root.foreground
          selectionColor: Util.alpha(root.accent, 0.35)
          selectedTextColor: root.foreground
          font.family: root.fontFamily
          font.pixelSize: root.searchFontSize
          // A query is a line someone typed, and every provider fans out from
          // it — the web fallback interpolates it into a row title, the file
          // search hands it to fd. Bounding it here bounds all of them.
          maximumLength: root.maxQueryChars
          clip: true
          focus: true
          activeFocusOnTab: false
          selectByMouse: true
          inputMethodHints: Qt.ImhNoPredictiveText | Qt.ImhNoAutoUppercase

          onTextChanged: root.query = text

          Text {
            anchors.fill: parent
            visible: input.text.length === 0
            text: "Search for apps and commands…"
            textFormat: Text.PlainText
            color: root.chrome.dim
            font.family: input.font.family
            font.pixelSize: input.font.pixelSize
            verticalAlignment: Text.AlignVCenter
            elide: Text.ElideRight
          }

          BoundedPaste { id: searchPaste; target: input }

          // BeforeItem so navigation and activation win over text editing;
          // anything not handled here falls through to normal typing, which
          // keeps Ctrl+V, selection and caret movement intact.
          Keys.priority: Keys.BeforeItem
          Keys.onPressed: function(event) {
            typingGuard.restart()
            if (searchPaste.handleKey(event)) return
            // Holding Enter must not confirm the row it has just armed.
            if (event.isAutoRepeat && (event.key === Qt.Key_Return || event.key === Qt.Key_Enter)) {
              event.accepted = true
              return
            }
            if (root.menuKey(event)) {
              event.accepted = true
              return
            }
            if (root.aiActive) {
              if (event.key === Qt.Key_Escape) {
                root.dismiss()
                event.accepted = true
                return
              }
              if (event.key === Qt.Key_Tab || event.key === Qt.Key_Return || event.key === Qt.Key_Enter) {
                if (event.key === Qt.Key_Tab) aiPanel.focusFirst()
                event.accepted = true
                return
              }
              if (event.key === Qt.Key_Down || event.key === Qt.Key_PageDown
                  || event.key === Qt.Key_Up || event.key === Qt.Key_PageUp) {
                aiPanel.scrollBy((event.key === Qt.Key_Down ? 1 : event.key === Qt.Key_Up ? -1
                  : event.key === Qt.Key_PageDown ? 6 : -6) * root.rowHeight)
                event.accepted = true
                return
              }
            }
            if (event.key === Qt.Key_R && event.modifiers === Qt.ControlModifier
                && root.revealSelectedFile()) {
              event.accepted = true
              return
            }
            var down = event.key === Qt.Key_Down
              || (event.key === Qt.Key_N && event.modifiers === Qt.ControlModifier)
            var up = event.key === Qt.Key_Up
              || (event.key === Qt.Key_P && event.modifiers === Qt.ControlModifier)
            if (root.folderPath && (down || up
                || event.key === Qt.Key_PageDown || event.key === Qt.Key_PageUp)) {
              if (root.folderProcess) root.folderProcess.running = false
              root.folderProcess = null
              var step = down ? 1 : up ? -1
                : event.key === Qt.Key_PageDown ? 8 : -8
              root.folderIndex = Math.max(0, Math.min(root.folderRows.length - 1, root.folderIndex + step))
              event.accepted = true
              return
            }
            if (root.folderPath && (event.key === Qt.Key_Return || event.key === Qt.Key_Enter
                || (event.key === Qt.Key_C && event.modifiers === Qt.ControlModifier
                    && input.selectedText.length === 0))) {
              var entry = root.folderRows[root.folderIndex]
              if (entry && entry.kind === "file") {
                if (event.key === Qt.Key_C) root.copyText(entry.payload.path)
                else if (event.modifiers & Qt.ShiftModifier)
                  root.openContainingFolder(entry.payload.path, entry.payload.dir)
                else root.openPath(entry.payload.path)
              }
              event.accepted = true
              return
            }
            // The arrows are claimed only when they browse; anywhere else they
            // stay caret keys for the query.
            if ((event.key === Qt.Key_Right || event.key === Qt.Key_Left)
                && event.modifiers === Qt.NoModifier && root.navigatingResults) {
              var browsed = event.key === Qt.Key_Right
                ? root.enterFolder() || root.folderPath !== ""
                : root.leaveFolder()
              if (browsed) {
                event.accepted = true
                return
              }
              if (event.key === Qt.Key_Left) root.navigatingResults = false
            }
            if (event.key === Qt.Key_Escape) {
              if (root.folderPath) { root.resetFolders(); root.rebuild() }
              else if (input.text.length > 0) input.text = ""
              else root.dismiss()
              event.accepted = true
            } else if (down) {
              root.select(1)
              root.navigatingResults = true
              event.accepted = true
            } else if (up) {
              root.select(-1)
              root.navigatingResults = true
              event.accepted = true
            } else if (event.key === Qt.Key_PageDown) {
              root.navigatingResults = true
              root.selectPage(1)
              event.accepted = true
            } else if (event.key === Qt.Key_PageUp) {
              root.navigatingResults = true
              root.selectPage(-1)
              event.accepted = true
            } else if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) {
              var secondary = (event.modifiers & Qt.ShiftModifier) || (event.modifiers & Qt.ControlModifier)
              root.activateSelection(secondary ? true : false)
              event.accepted = true
            } else if (event.key === Qt.Key_C && (event.modifiers & Qt.ControlModifier)
                && input.selectedText.length === 0 && root.copyPathTarget() !== "") {
              // Ctrl+C on a file result copies its path, the way Cmd+C does in
              // Spotlight. Only when nothing is selected in the query: with a
              // selection this is an ordinary copy and has to stay one.
              root.copySelectedPath()
              event.accepted = true
            } else if (event.key === Qt.Key_Tab) {
              var completion = Query.completionText(root.folderPath
                ? root.folderRows[root.folderIndex] : root.rows[root.targetIndex()])
              if (completion) {
                input.text = completion
                input.cursorPosition = input.text.length
              }
              event.accepted = true
            }
          }
        }
      }

      // Both dividers stop where a row's highlight stops, so the list reads as
      // one column with two rules across it rather than as three stacked bands.
      Rectangle {
        id: searchDivider
        anchors { top: searchRow.bottom; left: parent.left; right: parent.right }
        anchors.leftMargin: root.listPadding
        anchors.rightMargin: root.listPadding
        height: root.hairline
        color: root.dividerColor
      }

      Item {
        id: resultsArea
        anchors {
          top: searchDivider.bottom
          left: parent.left
        }
        anchors.topMargin: root.listPadding
        anchors.bottomMargin: root.listPadding
        width: root.previewShown ? Math.round(card.width * 0.58) : card.width
        height: card.bodyHeight
        visible: !root.aiActive

        ListView {
          id: resultList
          anchors.fill: parent
          model: displayModel
          clip: true
          boundsBehavior: Flickable.StopAtBounds
          currentIndex: root.selectedIndex
          highlightMoveDuration: 0
          section.property: "rowSection"
          section.delegate: Item {
            required property string section

            width: resultList.width
            height: section.length > 0 ? root.sectionHeight : 0

            Text {
              text: parent.section
              textFormat: Text.PlainText
              elide: Text.ElideRight
              color: root.chrome.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              anchors.left: parent.left
              anchors.leftMargin: root.gutter
              anchors.right: parent.right
              anchors.rightMargin: root.gutter
              anchors.bottom: parent.bottom
              anchors.bottomMargin: Style.space(3)
            }
          }

          // The delegate root spans the full view width and is left where the
          // view puts it: a vertical ListView positions its delegates itself
          // and overwrites any `x` set here, which would push the whole inset
          // to one side. The padding belongs on the surface inside instead.
          delegate: Item {
            id: resultRow
            required property int index
            required property int rowIndex
            required property string rowTitle
            required property string rowSubtitle
            required property string rowAccessory
            required property string rowIcon
            required property string rowIconFont
            required property string rowImage
            required property bool rowMono
            required property string rowState
            required property bool selectable

            readonly property bool hasCursor: root.cursorActive && resultRow.index === root.selectedIndex
            readonly property bool showSwitch: resultRow.rowState.length > 0
              && root.toggleStates[resultRow.rowState] !== undefined
            readonly property bool armed: root.armedKey.length > 0
              && root.rows[resultRow.rowIndex]
              && root.rows[resultRow.rowIndex].key === root.armedKey

            width: ListView.view.width
            height: root.rowHeight

            Rectangle {
              id: rowSurface
              anchors.fill: parent
              anchors.leftMargin: root.listPadding
              anchors.rightMargin: root.listPadding
              radius: root.rowRadius
              color: resultRow.armed
                ? root.chrome.armedFill
                : (resultRow.hasCursor ? root.selectedBackground : "transparent")
            }

            Image {
              id: rowImageItem
              visible: resultRow.rowImage.length > 0
              source: resultRow.rowImage
              width: Style.space(20)
              height: Style.space(20)
              fillMode: Image.PreserveAspectFit
              sourceSize.width: width * Screen.devicePixelRatio
              sourceSize.height: height * Screen.devicePixelRatio
              // Theme icons load on the GUI thread: Quickshell's image:// providers
              // use QIcon, which isn't safe off the main thread (omacom/omarchy#16176).
              asynchronous: !String(source).startsWith("image://")
              // Each open maps a new surface, and its scale makes Qt reload the icon.
              retainWhileLoading: true
              anchors.left: rowSurface.left
              anchors.leftMargin: root.rowInset
              anchors.verticalCenter: rowSurface.verticalCenter
            }

            Text {
              id: rowGlyph
              visible: resultRow.rowImage.length === 0
              text: resultRow.rowIcon
              textFormat: Text.PlainText
              color: resultRow.hasCursor ? root.selectedText : root.foreground
              opacity: resultRow.hasCursor ? 1 : 0.75
              font.family: resultRow.rowIconFont || root.fontFamily
              font.pixelSize: Style.font.iconLarge
              width: Style.space(20)
              horizontalAlignment: Text.AlignHCenter
              anchors.left: rowSurface.left
              anchors.leftMargin: root.rowInset
              anchors.verticalCenter: rowSurface.verticalCenter
            }

            PillSwitch {
              id: rowSwitch
              visible: resultRow.showSwitch && !resultRow.armed
              checked: root.toggleStates[resultRow.rowState] === true
              accent: root.accent
              foreground: root.foreground
              anchors.right: rowSurface.right
              anchors.rightMargin: root.rowInset
              anchors.verticalCenter: rowSurface.verticalCenter
            }

            Text {
              id: accessoryText
              // The switch replaces the "Action" label rather than crowding it.
              visible: !rowSwitch.visible
              text: resultRow.armed ? "Press ↵ again to confirm" : resultRow.rowAccessory
              textFormat: Text.PlainText
              color: resultRow.armed ? root.chrome.error : root.chrome.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.body
              anchors.right: rowSurface.right
              anchors.rightMargin: root.rowInset
              anchors.verticalCenter: rowSurface.verticalCenter
            }

            Row {
              anchors.left: rowGlyph.right
              anchors.leftMargin: Style.space(10)
              anchors.right: rowSwitch.visible ? rowSwitch.left : accessoryText.left
              anchors.rightMargin: Style.space(14)
              anchors.verticalCenter: rowSurface.verticalCenter
              spacing: Style.space(8)

              Text {
                id: titleText
                text: resultRow.rowTitle
                textFormat: Text.PlainText
                color: resultRow.hasCursor ? root.selectedText : root.foreground
                opacity: resultRow.selectable ? 1 : 0.75
                font.family: resultRow.rowMono ? Style.font.family : root.fontFamily
                font.pixelSize: Style.font.title
                font.weight: resultRow.hasCursor ? Font.Medium : Font.Normal
                elide: Text.ElideRight
                width: Math.min(implicitWidth, parent.width)
                anchors.verticalCenter: parent.verticalCenter
              }

              Text {
                text: resultRow.rowSubtitle
                textFormat: Text.PlainText
                visible: resultRow.rowSubtitle.length > 0 && parent.width - titleText.width > Style.space(60)
                color: root.chrome.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.body
                elide: Text.ElideRight
                width: Math.max(0, parent.width - titleText.width - Style.space(10))
                anchors.verticalCenter: parent.verticalCenter
              }
            }

            // Fills the visible surface, not the delegate: the click target
            // should be exactly what the highlight shows.
            MouseArea {
              id: rowMouse
              anchors.fill: rowSurface
              hoverEnabled: true
              cursorShape: resultRow.selectable ? Qt.PointingHandCursor : Qt.ArrowCursor
              onEntered: root.selectFromPointer(resultRow.index, resultRow, {
                x: rowMouse.mouseX,
                y: rowMouse.mouseY
              })
              onPositionChanged: function(mouse) {
                root.selectFromPointer(resultRow.index, resultRow, mouse)
              }
              // Handled, so the second half of a double-click is not another
              // click and cannot confirm the row the first one armed.
              onDoubleClicked: {}
              onClicked: function(mouse) {
                if (!resultRow.selectable) return
                root.cursorActive = true
                root.selectedIndex = resultRow.index
                root.activate(resultRow.index, (mouse.modifiers & Qt.ShiftModifier) ? true : false)
              }
            }
          }
        }
      }

      Rectangle {
        id: previewDivider
        visible: root.previewShown
        anchors { top: searchDivider.bottom; bottom: footerDivider.top; left: resultsArea.right }
        width: root.hairline
        color: root.dividerColor
      }

      PreviewPane {
        id: previewPane
        visible: previewDivider.visible
        anchors {
          top: searchDivider.bottom
          bottom: footerDivider.top
          left: previewDivider.right
          right: parent.right
        }
        folderPath: root.folderPath
        folderRows: root.folderRows
        folderIndex: root.folderIndex
        preview: root.preview
        live: root.opened && visible
        foreground: root.foreground
        accent: root.accent
        fontFamily: root.fontFamily
        gutter: root.gutter - root.listPadding
      }

      AiPanel {
        id: aiPanel
        visible: panel.visible && root.aiActive
        anchors {
          top: searchDivider.bottom
          left: parent.left
          right: parent.right
        }
        height: card.bodyHeight + root.listPadding * 2
        foreground: root.foreground
        accent: root.accent
        fontFamily: root.fontFamily
        busy: root.aiBusy
        error: root.aiError
        progress: root.aiProgress
        result: root.aiResult
        helperCommand: root.helperArgv([])
        onCopyRequested: function(value) { root.copyText(value) }
        onOpenRequested: function(url) { root.openUrl(url) }
        onBackRequested: { root.aiActive = false; root.rebuild(); input.forceActiveFocus() }
        onDismissRequested: root.dismiss()
        onCancelRequested: { root.stopAi(); root.rebuild(); input.forceActiveFocus() }
        onScrollYChanged: if (root.opened && root.aiActive && (root.aiResult || root.aiBusy) && !aiPanel.restoringScroll)
          root.aiReadPosition = scrollY
      }

      Rectangle {
        id: footerDivider
        anchors { bottom: footer.top; left: parent.left; right: parent.right }
        anchors.leftMargin: root.listPadding
        anchors.rightMargin: root.listPadding
        height: root.hairline
        color: root.dividerColor
      }

      Item {
        id: footer
        anchors { bottom: parent.bottom; left: parent.left; right: parent.right }
        anchors.bottomMargin: root.hairline
        height: root.footerHeight

        Text {
          text: root.settingsSaveFailed ? "Settings not saved" : "󰣇  Omarchy"
          textFormat: Text.PlainText
          color: root.settingsSaveFailed ? root.chrome.error : root.chrome.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          anchors.left: parent.left
          // The mark sits inside the rail the rows use, so it reads as a corner
          // signature, but not so far out that it crowds the rounded corner.
          anchors.leftMargin: Style.space(15)
          anchors.verticalCenter: parent.verticalCenter
        }

        Row {
          anchors.right: parent.right
          anchors.rightMargin: root.gutter
          anchors.verticalCenter: parent.verticalCenter
          spacing: Style.space(14)

          Text {
            readonly property var sel: root.folderPath ? root.folderRows[root.folderIndex] : root.selectedRow()
            text: "→  Browse folder"
            visible: !root.aiActive && root.previewShown && sel !== null && sel !== undefined
              && sel.kind === "file" && sel.accessory === "Folder"
            textFormat: Text.PlainText
            color: root.chrome.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
          }

          Text {
            readonly property var sel: root.folderPath ? root.folderRows[root.folderIndex] : root.selectedRow()
            text: sel && sel.primaryLabel ? "↵  " + root.primaryLabelFor(sel) : ""
            visible: !root.aiActive && text.length > 0
            textFormat: Text.PlainText
            color: root.chrome.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
          }

          Text {
            readonly property var sel: root.folderPath ? root.folderRows[root.folderIndex] : root.selectedRow()
            text: sel && sel.secondaryLabel ? "⇧↵  " + sel.secondaryLabel : ""
            visible: !root.aiActive && text.length > 0
            textFormat: Text.PlainText
            color: root.chrome.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
          }

          Text {
            text: root.copyPathTarget() !== "" ? "⌃C  Copy path" : ""
            visible: !root.aiActive && text.length > 0
            textFormat: Text.PlainText
            color: root.chrome.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
          }
        }
      }
    }

    SetupTour {
      id: tour
      opacity: root.presentationProgress
      scale: 0.98 + 0.02 * root.presentationProgress
      visible: root.tourActive
      anchors.centerIn: parent
      foreground: root.foreground
      accent: root.accent
      fontFamily: root.fontFamily
      surface: root.glassBackground
      surfaceBorder: root.glassBorder
      sheen: root.glassSheen
      hairline: root.hairline
      surfaceRadius: root.cardRadius
      rowRadius: root.rowRadius
      currentBinding: root.tourBinding.current
      previousBinding: root.tourBinding.previous
      bindingManaged: root.tourBinding.managed
      boundChords: root.tourBinding.bound
      bindingState: root.bindingState
      aiModels: root.aiModels
      onBindingRequested: function(chord) { root.writeBinding(chord) }
      onAiModelsRequested: function(provider) { root.refreshAiModels(provider) }
      onRevertRequested: root.revertBinding()
      onFinished: function(patch) { root.finishTour(patch) }
    }

    SettingsPanel {
      id: settingsPanel
      opacity: root.presentationProgress
      scale: 0.98 + 0.02 * root.presentationProgress
      visible: root.settingsActive
      anchors.centerIn: parent
      foreground: root.foreground
      accent: root.accent
      fontFamily: root.fontFamily
      surface: root.glassBackground
      surfaceBorder: root.glassBorder
      sheen: root.glassSheen
      hairline: root.hairline
      surfaceRadius: root.cardRadius
      rowRadius: root.rowRadius
      settings: root.settings
      aiModels: root.aiModels
      pendingSettings: Object.assign({}, root.settingsWrites.active, root.settingsWrites.pending)
      saveFailed: root.settingsSaveFailed
      saveError: root.settingsSaveError
      currentBinding: root.tourBinding.current
      availableHeight: Math.min(panel.height - Style.space(96),
                                Math.max(Style.space(420), panel.height * 0.5))
      onChanged: function(patch) { root.queueSettings(patch) }
      onAiModelsRequested: function(provider) { root.refreshAiModels(provider) }
      onClosed: root.closeSettingsPanel()
      onAction: function(name) {
        switch (name) {
        case "edit":
          root.editSettingsFile()
          break
        case "shortcut":
          root.leaveSettingsPanel()
          root.tourFromSettings = true
          root.showTour(1, true)
          break
        case "tour":
          root.leaveSettingsPanel()
          root.tourFromSettings = true
          root.showTour(0, false)
          break
        case "data":
          root.dismiss()
          root.openDataFolder()
          break
        case "reset":
          root.resetLearning()
          break
        case "retry":
          root.settingsWrites = SettingsQueue.retry(root.settingsWrites)
          root.flushSettings()
          break
        }
      }
    }
  }

}
