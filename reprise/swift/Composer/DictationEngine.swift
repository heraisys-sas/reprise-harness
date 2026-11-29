import AVFoundation
import CoreMedia
import Foundation
import Speech

// D1: DictationTranscriber .progressiveLongDictation fr-FR (WER 0,076, first
// result 136 ms in probe Q1) with a project vocabulary. Audio stays in memory:
// microphone tap → AnalyzerInput stream → SpeechAnalyzer; nothing is written.

enum TranscriptEvent: Sendable {
    case volatile(String), final(String), level(Float)
}

enum DictationError: Error { case noAudioFormat, noInputDevice }

/// Converts tap buffers on the audio thread; never touches actor state.
private final class AudioTap: @unchecked Sendable {
    let converter: AVAudioConverter?
    let format: AVAudioFormat
    let input: AsyncStream<AnalyzerInput>.Continuation
    let events: AsyncStream<TranscriptEvent>.Continuation

    init(from natural: AVAudioFormat, to format: AVAudioFormat,
         input: AsyncStream<AnalyzerInput>.Continuation, events: AsyncStream<TranscriptEvent>.Continuation) {
        self.converter = natural == format ? nil : AVAudioConverter(from: natural, to: format)
        self.format = format
        self.input = input
        self.events = events
    }

    func process(_ buffer: AVAudioPCMBuffer) {
        if let samples = buffer.floatChannelData?[0], buffer.frameLength > 0 {
            var sum: Float = 0
            for index in 0..<Int(buffer.frameLength) { sum += samples[index] * samples[index] }
            events.yield(.level(min(1, (sum / Float(buffer.frameLength)).squareRoot() * 8)))
        }
        guard let converter else { input.yield(AnalyzerInput(buffer: buffer)); return }
        let ratio = format.sampleRate / buffer.format.sampleRate
        guard let output = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(Double(buffer.frameLength) * ratio) + 32) else { return }
        var consumed = false
        var error: NSError?
        converter.convert(to: output, error: &error) { _, status in
            if consumed { status.pointee = .noDataNow; return nil }
            consumed = true
            status.pointee = .haveData
            return buffer
        }
        if error == nil, output.frameLength > 0 { input.yield(AnalyzerInput(buffer: output)) }
    }
}

actor DictationEngine {
    static let locale = Locale(identifier: "fr-FR")
    private var audio: AVAudioEngine?
    private var analyzer: SpeechAnalyzer?
    private var input: AsyncStream<AnalyzerInput>.Continuation?
    private var events: AsyncStream<TranscriptEvent>.Continuation?
    private var results: Task<Void, Never>?
    private var ticker: Task<Void, Never>?
    private var coalescer = VolatileCoalescer(interval: 0.1)

    static func transcriber() -> DictationTranscriber {
        DictationTranscriber(locale: locale, preset: .progressiveLongDictation)
    }

    static func assetStatus() async -> AssetInventory.Status {
        await AssetInventory.status(forModules: [transcriber()])
    }

    /// Explicit download only (never implicit); progress is 0…1.
    static func installAssets(progress: @escaping @Sendable (Double) -> Void) async throws {
        guard let request = try await AssetInventory.assetInstallationRequest(supporting: [transcriber()]) else { return }
        let watcher = Task {
            while !Task.isCancelled {
                progress(request.progress.fractionCompleted)
                try? await Task.sleep(for: .milliseconds(200))
            }
        }
        defer { watcher.cancel() }
        try await request.downloadAndInstall()
        progress(1)
    }

    /// Starts listening; the caller already checked the microphone permission.
    func start(vocabulary: [String]) async throws -> AsyncStream<TranscriptEvent> {
        await cancel()
        let transcriber = Self.transcriber()
        let analyzer = SpeechAnalyzer(modules: [transcriber])
        let context = AnalysisContext()
        context.contextualStrings[.general] = vocabulary
        try await analyzer.setContext(context)
        guard let format = await SpeechAnalyzer.bestAvailableAudioFormat(compatibleWith: [transcriber]) else { throw DictationError.noAudioFormat }
        try await analyzer.prepareToAnalyze(in: format)

        let (inputs, input) = AsyncStream<AnalyzerInput>.makeStream()
        // Unbounded: a final result is never dropped (volatiles are already coalesced).
        let (stream, events) = AsyncStream<TranscriptEvent>.makeStream(bufferingPolicy: .unbounded)
        let audio = AVAudioEngine()
        let node = audio.inputNode
        let natural = node.outputFormat(forBus: 0)
        // No input device (Mac mini without a microphone): installTap would raise.
        guard natural.sampleRate > 0, natural.channelCount > 0 else { throw DictationError.noInputDevice }
        guard natural == format || AVAudioConverter(from: natural, to: format) != nil else { throw DictationError.noAudioFormat }
        let tap = AudioTap(from: natural, to: format, input: input, events: events)

        self.audio = audio; self.analyzer = analyzer; self.input = input; self.events = events
        coalescer = VolatileCoalescer(interval: 0.1)
        results = Task { [weak self] in
            do {
                for try await result in transcriber.results {
                    let text = String(result.text.characters)
                    let isFinal = CMTimeCompare(result.range.end, result.resultsFinalizationTime) <= 0
                    await self?.receive(text, isFinal: isFinal)
                }
            } catch {}
        }
        ticker = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: .milliseconds(100))
                await self?.tick()
            }
        }
        do {
            node.installTap(onBus: 0, bufferSize: 4096, format: natural) { buffer, _ in tap.process(buffer) }
            audio.prepare()
            try audio.start()
            try await analyzer.start(inputSequence: inputs)
        } catch {
            await cancel()
            throw error
        }
        return stream
    }

    private func receive(_ text: String, isFinal: Bool) {
        if isFinal {
            coalescer.finalize()
            events?.yield(.final(text))
        } else if let value = coalescer.offer(text, now: ProcessInfo.processInfo.systemUptime) {
            events?.yield(.volatile(value))
        }
    }

    private func tick() {
        if let value = coalescer.tick(now: ProcessInfo.processInfo.systemUptime) { events?.yield(.volatile(value)) }
    }

    /// Stops the microphone and waits for the last final results.
    func stop() async {
        stopAudio()
        input?.finish()
        try? await analyzer?.finalizeAndFinishThroughEndOfInput()
        await results?.value
        finish()
    }

    func cancel() async {
        stopAudio()
        input?.finish()
        await analyzer?.cancelAndFinishNow()
        results?.cancel()
        finish()
    }

    private func stopAudio() {
        audio?.inputNode.removeTap(onBus: 0)
        audio?.stop()
        audio = nil
    }

    private func finish() {
        ticker?.cancel()
        events?.finish()
        analyzer = nil; input = nil; events = nil; results = nil; ticker = nil
    }
}
