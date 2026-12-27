import Foundation

/// Shared sanitized Python child-process launcher for Reprise.app.
enum RepriseProcess {
    static let strippedEnvKeys = ["PYTHONHOME", "PYTHONPATH", "PYTHONUSERBASE", "PYTHONSTARTUP"]

    static func sanitizedEnvironment() -> [String: String] {
        var environment = ProcessInfo.processInfo.environment
        for name in strippedEnvKeys { environment.removeValue(forKey: name) }
        environment["PYTHONNOUSERSITE"] = "1"
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        return environment
    }

    static func buildArguments(python: String, script: URL, bundled: Bool, args: [String]) -> [String] {
        (python == "/usr/bin/env" ? ["python3"] : [])
            + (bundled ? ["-E", "-s", "-B"] : [])
            + [script.path] + args
    }

    static func makeProcess(python: String, script: URL, bundled: Bool, args: [String]) -> Process {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: python)
        process.arguments = buildArguments(python: python, script: script, bundled: bundled, args: args)
        process.environment = sanitizedEnvironment()
        return process
    }

    /// Terminates cleanly with SIGTERM, escalating to SIGKILL after `graceSeconds`.
    static func stop(_ process: Process, graceSeconds: TimeInterval = 5, killGraceSeconds: TimeInterval = 2) {
        guard process.isRunning else { return }
        process.terminate()
        let stopDeadline = Date().addingTimeInterval(graceSeconds)
        while process.isRunning && Date() < stopDeadline { Thread.sleep(forTimeInterval: 0.1) }
        if process.isRunning {
            kill(process.processIdentifier, SIGKILL)
            let killDeadline = Date().addingTimeInterval(killGraceSeconds)
            while process.isRunning && Date() < killDeadline { Thread.sleep(forTimeInterval: 0.1) }
        }
    }

    struct Output {
        let stdout: Data
        let stderr: Data
        let status: Int32
        let terminationReason: Process.TerminationReason
    }

    /// Lets the UI stop a running command: SIGTERM first, so that Python releases its resources.
    final class StopHandle: @unchecked Sendable {
        private let lock = NSLock()
        private var process: Process?
        private var stopped = false

        fileprivate func attach(_ started: Process) {
            let late = lock.withLock { process = started; return stopped }
            if late { stop() }
        }

        /// Returns at once; the command ends in the background, within `graceSeconds`.
        func stop(graceSeconds: TimeInterval = 15) {
            let running = lock.withLock { stopped = true; return process }
            guard let running else { return }
            DispatchQueue.global(qos: .userInitiated).async { RepriseProcess.stop(running, graceSeconds: graceSeconds) }
        }
    }

    /// Runs a Python script synchronously (call off main thread), draining stderr in parallel.
    static func runSync(
        python: String,
        script: URL,
        bundled: Bool,
        args: [String],
        input: Data? = nil,
        timeout: TimeInterval = 15,
        captureStderr: Bool = false,
        onStderrLine: (@Sendable (String) -> Void)? = nil,
        handle: StopHandle? = nil
    ) -> Output? {
        let process = makeProcess(python: python, script: script, bundled: bundled, args: args)
        let outPipe = Pipe()
        let errPipe = captureStderr ? Pipe() : nil
        let inPipe = input != nil ? Pipe() : nil
        process.standardOutput = outPipe
        process.standardError = errPipe ?? FileHandle.nullDevice
        process.standardInput = inPipe ?? FileHandle.nullDevice
        do { try process.run() } catch { return nil }
        handle?.attach(process)
        let timedOut = DispatchQueue.global()
        let killItem = DispatchWorkItem { if process.isRunning { process.terminate() } }
        timedOut.asyncAfter(deadline: .now() + timeout, execute: killItem)
        var errData = Data()
        let group = DispatchGroup()
        if let errPipe {
            group.enter()
            DispatchQueue.global(qos: .utility).async {
                if let onStderrLine {
                    var line = Data()
                    while case let chunk = errPipe.fileHandleForReading.availableData, !chunk.isEmpty {
                        errData.append(chunk)
                        line.append(chunk)
                        while let end = line.firstIndex(of: 0x0A) {
                            onStderrLine(String(decoding: line[line.startIndex..<end], as: UTF8.self))
                            line = Data(line[line.index(after: end)...])
                        }
                    }
                } else {
                    errData = errPipe.fileHandleForReading.readDataToEndOfFile()
                }
                group.leave()
            }
        }
        if let input, let inPipe {
            inPipe.fileHandleForWriting.write(input)
            try? inPipe.fileHandleForWriting.close()
        }
        let outData = outPipe.fileHandleForReading.readDataToEndOfFile()
        group.wait()
        process.waitUntilExit()
        killItem.cancel()
        return Output(stdout: outData, stderr: errData, status: process.terminationStatus, terminationReason: process.terminationReason)
    }

    static func runJSON(
        python: String,
        script: URL,
        bundled: Bool,
        args: [String],
        input: Data? = nil,
        timeout: TimeInterval = 15,
        acceptNonZeroJSON: Bool = false
    ) -> [String: Any]? {
        guard let output = runSync(python: python, script: script, bundled: bundled, args: args, input: input, timeout: timeout) else {
            return nil
        }
        if !acceptNonZeroJSON && output.status != 0 { return nil }
        return (try? JSONSerialization.jsonObject(with: output.stdout)) as? [String: Any]
    }
}
