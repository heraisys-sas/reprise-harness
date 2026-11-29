import AppKit
import SwiftUI

/// Floating, non-activating panel (Spotlight-like): one speaks to Reprise
/// without stealing the editor's focus. It still becomes key so the
/// transcript and the card can be edited; Escape closes and keeps the draft.
final class ComposerPanel: NSPanel {
    var onEscape: (() -> Void)?

    init() {
        super.init(contentRect: NSRect(x: 0, y: 0, width: 560, height: 300),
                   styleMask: [.borderless, .nonactivatingPanel, .fullSizeContentView], backing: .buffered, defer: true)
        isFloatingPanel = true
        level = .floating
        collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        isMovableByWindowBackground = true
        hidesOnDeactivate = false
        isReleasedWhenClosed = false
        becomesKeyOnlyIfNeeded = false
        backgroundColor = .clear
        isOpaque = false
        hasShadow = true
        setAccessibilityTitle("Parler à Reprise")
    }

    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
    override func cancelOperation(_ sender: Any?) { onEscape?() }
}

@MainActor final class ComposerController {
    private static var shared: ComposerController?
    let model: RequestComposerModel
    private let panel = ComposerPanel()
    private weak var app: App?

    static func shared(for app: App) -> ComposerController {
        if let shared { return shared }
        let created = ComposerController(app: app)
        shared = created
        return created
    }

    private init(app: App) {
        self.app = app
        let script = app.root.appendingPathComponent("request_composer_cli.py")
        model = RequestComposerModel(helper: ComposerHelper(python: app.python, script: script, bundled: app.usesBundledRuntime))
        let host = NSHostingController(rootView: ComposerView(model: model))
        host.sizingOptions = [.preferredContentSize]
        host.view.wantsLayer = true
        host.view.layer?.backgroundColor = .clear
        panel.contentViewController = host
        panel.onEscape = { [weak self] in self?.model.close() }
        model.onClose = { [weak self] in self?.panel.orderOut(nil) }
    }

    func toggle() { panel.isVisible ? model.close() : show() }

    func show() {
        model.projects = (app?.projects ?? []).compactMap { $0["name"] as? String ?? $0["id"] as? String }.sorted()
        if !model.project.isEmpty, !model.projects.contains(model.project) { model.project = "" }
        place()
        panel.makeKeyAndOrderFront(nil)
    }

    /// Centered in the upper third of the screen under the pointer.
    private func place() {
        let mouse = NSEvent.mouseLocation
        guard let screen = NSScreen.screens.first(where: { $0.frame.contains(mouse) }) ?? NSScreen.main else { return }
        let area = screen.visibleFrame
        let size = panel.frame.size
        panel.setFrameTopLeftPoint(NSPoint(x: area.midX - size.width / 2, y: area.maxY - area.height / 6))
    }
}
