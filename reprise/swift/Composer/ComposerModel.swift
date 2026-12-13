import AVFoundation
import AppKit
import Foundation
import Observation
import SwiftUI

/// Runs reprise/request_composer_cli.py with JSON on stdin (never argv: the
/// text may hold a secret). Same interpreter hygiene as App.execute, but the
/// reply is read whatever the exit code: write_uncertain is not a crash.
struct ComposerHelper: Sendable {
    var python: String
    var script: URL
    var bundled: Bool

    func call(_ request: [String: Any]) async -> [String: Any]? {
        guard let input = try? JSONSerialization.data(withJSONObject: request) else { return nil }
        let python = python, script = script, bundled = bundled
        return await Task.detached(priority: .userInitiated) { () -> [String: Any]? in
            let process = Process(), output = Pipe(), stdin = Pipe()
            process.executableURL = URL(fileURLWithPath: python)
            process.arguments = (python == "/usr/bin/env" ? ["python3"] : []) + (bundled ? ["-E", "-s", "-B"] : []) + [script.path]
            var environment = ProcessInfo.processInfo.environment
            for name in ["PYTHONHOME", "PYTHONPATH", "PYTHONUSERBASE", "PYTHONSTARTUP"] { environment.removeValue(forKey: name) }
            environment["PYTHONNOUSERSITE"] = "1"
            environment["PYTHONDONTWRITEBYTECODE"] = "1"
            process.environment = environment
            process.standardInput = stdin; process.standardOutput = output; process.standardError = FileHandle.nullDevice
            do { try process.run() } catch { return nil }
            DispatchQueue.global().asyncAfter(deadline: .now() + 15) { if process.isRunning { process.terminate() } }
            stdin.fileHandleForWriting.write(input)
            try? stdin.fileHandleForWriting.close()
            let data = output.fileHandleForReading.readDataToEndOfFile()
            process.waitUntilExit()
            return (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
        }.value
    }
}

/// State of the « Parler à Reprise » panel. The transcript stays in memory
/// (never in the inbox, never on disk); only the confirmed card is deposited.
@MainActor @Observable final class RequestComposerModel {
    var phase: ComposerPhase = .idle
    var issue: ComposerIssue?
    var finalText = ""
    var volatileText = ""
    var levels: [Float] = Array(repeating: 0, count: 24)
    var startedAt: Date?
    var transcript = "" { didSet { if transcript != oldValue { scheduleTokenCount() } } }
    var tokens: TokenEstimate?
    var contextLimit = 8192
    var structuredTail = false
    var card = RequestCard()
    var decision = RoutingDecision()
    var projects: [String] = []
    var project = UserDefaults.standard.string(forKey: "ComposerProject") ?? "" {
        didSet { UserDefaults.standard.set(project, forKey: "ComposerProject"); card.project = project }
    }
    var modelState: ModelState = .unavailable("Modèle local : vérification…")
    var dictationState: (label: String, tone: StatusTone) = ("Dictée fr-FR : vérification…", .neutral)
    var installProgress: Double?
    var depositedID: String?
    /// Plain deposit (no card) chosen explicitly: routing only from the rules.
    var plainMode = false

    @ObservationIgnored private let helper: ComposerHelper
    @ObservationIgnored private let engine = DictationEngine()
    @ObservationIgnored private let structurer = RequestStructurer()
    @ObservationIgnored private var listening: Task<Void, Never>?
    @ObservationIgnored private var tokenTask: Task<Void, Never>?
    @ObservationIgnored private var pendingDeposit: (id: String, payload: [String: String])?
    @ObservationIgnored var onClose: (() -> Void)?

    init(helper: ComposerHelper) { self.helper = helper }

    var listeningNow: Bool { phase == .listening }
    var depositText: String { plainMode ? plainDeposit(transcript, project: project) : card.serialized }
    var depositBytes: Int { depositText.utf8.count }
    var canDeposit: Bool {
        (1...RequestCard.maxBytes).contains(depositBytes) && !decision.blocksDeposit && decision.role != .refus
    }

    // MARK: capabilities

    func refreshCapabilities() async {
        modelState = RequestStructurer.modelState
        contextLimit = RequestStructurer.contextSize
        switch await DictationEngine.assetStatus() {
        case .installed: dictationState = ("Dictée fr-FR", .ok)
        case .downloading: dictationState = ("Dictée fr-FR : téléchargement", .attention)
        case .supported: dictationState = ("Dictée fr-FR non installée", .neutral)
        default: dictationState = ("Dictée fr-FR non prise en charge", .problem)
        }
    }

    // MARK: dictation

    func toggleDictation() { phase == .listening ? stopDictation() : startDictation() }

    func startDictation() {
        guard [.idle, .transcribed].contains(phase) else { return }
        issue = nil
        // Without NSMicrophoneUsageDescription, touching the mic kills the app (TCC).
        guard Bundle.main.object(forInfoDictionaryKey: "NSMicrophoneUsageDescription") != nil else { issue = .micUnconfigured; return }
        listening = Task { [weak self] in
            guard let self else { return }
            switch AVCaptureDevice.authorizationStatus(for: .audio) {
            case .authorized: break
            case .notDetermined:
                guard await AVCaptureDevice.requestAccess(for: .audio) else { self.issue = .micDenied; return }
            default: self.issue = .micDenied; return
            }
            guard await DictationEngine.assetStatus() == .installed else { self.issue = .dictationAsset; return }
            do {
                let stream = try await self.engine.start(vocabulary: dictationVocabulary + self.projects)
                self.finalText = self.transcript.isEmpty ? "" : self.transcript + " "
                self.volatileText = ""
                self.startedAt = Date()
                self.phase = .listening
                for await event in stream { self.apply(event) }
            } catch {
                self.issue = .dictationFailed
                self.phase = self.transcript.isEmpty ? .idle : .transcribed
            }
        }
    }

    private func apply(_ event: TranscriptEvent) {
        switch event {
        case .volatile(let text): volatileText = text
        case .final(let text):
            finalText += text
            volatileText = ""
            transcript = finalText.trimmingCharacters(in: .whitespacesAndNewlines)
        case .level(let level): levels = Array(levels.dropFirst()) + [level]
        }
    }

    func stopDictation() {
        guard phase == .listening else { return }
        Task {
            await engine.stop()
            await listening?.value  // every final consumed before the transcript becomes editable
            transcript = (finalText + volatileText).trimmingCharacters(in: .whitespacesAndNewlines)
            volatileText = ""
            levels = levels.map { _ in 0 }
            phase = .transcribed
            announce(transcript.isEmpty ? "Dictée terminée, aucun texte" : "Dictée terminée, texte modifiable")
        }
    }

    func typeInstead() {
        issue = nil
        if phase == .idle { phase = .transcribed }
    }

    func installDictation() {
        installProgress = 0
        Task {
            do {
                try await DictationEngine.installAssets { value in Task { @MainActor in self.installProgress = value } }
                issue = nil
            } catch { issue = .dictationFailed }
            installProgress = nil
            await refreshCapabilities()
        }
    }

    // MARK: context gauge (D5)

    private func scheduleTokenCount() {
        tokenTask?.cancel()
        let text = transcript
        tokenTask = Task {
            try? await Task.sleep(for: .milliseconds(400))
            guard !Task.isCancelled else { return }
            let estimate = await structurer.tokens(for: text)
            if !Task.isCancelled { tokens = estimate }
        }
    }

    // MARK: structuring and routing (D2, D3)

    func structure(tail: Bool = false, retried: Bool = false) {
        guard !transcript.isEmpty, [.transcribed, .card].contains(phase) || issue != nil else { return }
        issue = nil
        plainMode = false
        phase = .structuring
        Task {
            let rule = await route(transcript)
            var text = transcript
            let estimate = await structurer.tokens(for: text)
            tokens = estimate
            if estimate.count > structuringTailThreshold {
                guard tail else {
                    issue = .contextExceeded(used: estimate.count, limit: structuringTailThreshold)
                    phase = .transcribed
                    return
                }
                text = transcriptTail(text, fraction: Double(structuringTailThreshold - 900) / Double(estimate.count))
            }
            structuredTail = text != transcript
            switch await structurer.structure(text) {
            case .success(let request):
                card = RequestCard(request, project: project)
                decision = RoutingDecision(rule: rule, modelRole: RepriseRole(rawValue: request.role.rawValue),
                                           modelReason: String(request.raison.prefix(120)))
                phase = .card
                announce("Fiche proposée : " + (decision.role?.label ?? "rôle à choisir"))
            case .failure(.busy) where !retried:
                try? await Task.sleep(for: .seconds(2))
                phase = .transcribed
                structure(tail: tail, retried: true)
            case .failure(let failure):
                decision = RoutingDecision(rule: rule)
                issue = failure
                phase = .transcribed
                announce(failure.title)
            }
        }
    }

    /// « Déposer le texte seul » : no model, rules still apply.
    func preparePlainDeposit() {
        issue = nil
        Task {
            decision = RoutingDecision(rule: await route(transcript))
            plainMode = true
            confirm()
        }
    }

    private func route(_ text: String) async -> RuleVerdict? {
        let reply = await helper.call(["action": "route", "text": text])
        return RuleVerdict(json: reply?["result"] as? [String: Any])
    }

    func choose(_ role: RepriseRole) {
        decision.override = role == decision.proposed && decision.override == nil ? nil : role
    }

    func edited(_ field: RequestCard.Field) { card.proposed.remove(field) }

    // MARK: deposit (D4: inbox v2, no delegation)

    func confirm() {
        if decision.blocksDeposit { issue = .secretDetected; return }
        guard (1...RequestCard.maxBytes).contains(depositBytes) else { issue = .tooLarge(depositBytes); return }
        phase = .confirming
    }

    func backToEdit() {
        phase = plainMode ? .transcribed : .card
        plainMode = false
    }

    func deposit() {
        guard canDeposit else { confirm(); return }
        var payload = ["text": depositText]
        if let role = decision.role, let source = decision.source {
            payload["role"] = role.rawValue
            payload["source"] = source
            if let reason = inboxReason(decision.reason) { payload["reason"] = reason }
        }
        // Same identity for a retry of the same content (WriteUncertain);
        // a different content gets a new one (the old may exist: doublon possible).
        let id = pendingDeposit?.payload == payload ? pendingDeposit!.id : UUID().uuidString.lowercased()
        pendingDeposit = (id, payload)
        phase = .depositing
        Task {
            var request: [String: Any] = payload
            request["action"] = "deposit"
            request["id"] = id
            let reply = await helper.call(request)
            let status = reply?["status"] as? String
            let result = reply?["result"] as? [String: Any]
            if let failure = ComposerIssue.inbox(status) {
                issue = failure
                phase = .confirming
                announce(failure.title)
                return
            }
            guard result?["status"] as? String == "pending" else { issue = .inboxUnavailable; phase = .confirming; return }
            // The draft is cleared only after the pending receipt.
            depositedID = id
            pendingDeposit = nil
            phase = .deposited(id)
            announce("Déposé dans l’inbox, aucune délégation lancée")
            if !NSWorkspace.shared.isVoiceOverEnabled {
                try? await Task.sleep(for: .seconds(2))
                if case .deposited = phase { reset(); onClose?() }
            }
        }
    }

    func reset() {
        listening?.cancel()
        Task { await engine.cancel() }
        phase = .idle; issue = nil; finalText = ""; volatileText = ""; transcript = ""; tokens = nil
        card = RequestCard(project: project); decision = RoutingDecision(); plainMode = false; structuredTail = false
    }

    /// Escape: stop listening, keep the draft for the next opening.
    func close() {
        if phase == .listening { stopDictation() }
        if case .deposited = phase { reset() }
        onClose?()
    }

    func openPrivacySettings() {
        if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone") { NSWorkspace.shared.open(url) }
    }

    /// Volatile text is never announced; at most one announcement per event.
    private func announce(_ text: String) {
        AccessibilityNotification.Announcement(text).post()
    }
}
