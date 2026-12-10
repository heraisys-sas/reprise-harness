import CoreML
import CreateML
import Foundation
import NaturalLanguage

func fail(_ message: String) -> Never {
    FileHandle.standardError.write(Data((message + "\n").utf8))
    exit(1)
}

func argValue(_ flag: String, in args: [String]) -> String? {
    guard let idx = args.firstIndex(of: flag), idx + 1 < args.count else { return nil }
    return args[idx + 1]
}

func runTrain(_ args: [String]) throws {
    guard let algoName = argValue("--algo", in: args),
          let trainPath = argValue("--train", in: args),
          let outPath = argValue("--out", in: args) else {
        fail("Usage: coreml_filter train --algo maxent|crf|static|elmo|dynamic|bert --train FILE --out MODEL.mlmodel")
    }
    let data = try Data(contentsOf: URL(fileURLWithPath: trainPath))
    guard let trainingDict = try JSONSerialization.jsonObject(with: data) as? [String: [String]] else {
        fail("Invalid JSON training data: expected [String: [String]]")
    }
    let algorithm: MLTextClassifier.ModelAlgorithmType
    let effectiveAlgo: String
    switch algoName {
    case "maxent":
        algorithm = .maxEnt(revision: nil)
        effectiveAlgo = "maxEnt"
    case "crf":
        algorithm = .crf(revision: nil)
        effectiveAlgo = "crf"
    case "static":
        algorithm = .transferLearning(.staticEmbedding, revision: nil)
        effectiveAlgo = "staticEmbedding"
    case "elmo":
        guard #available(macOS 14.0, *) else {
            fail("elmo requires macOS 14+")
        }
        algorithm = .transferLearning(.elmoEmbedding, revision: nil)
        effectiveAlgo = "elmoEmbedding"
    case "dynamic":
        if #available(macOS 14.0, *) {
            algorithm = .transferLearning(.elmoEmbedding, revision: nil)
            effectiveAlgo = "elmoEmbedding"
        } else {
            algorithm = .transferLearning(.dynamicEmbedding, revision: nil)
            effectiveAlgo = "dynamicEmbedding"
        }
    case "bert":
        guard #available(macOS 14.0, *) else {
            fail("bert requires macOS 14+")
        }
        algorithm = .transferLearning(.bertEmbedding, revision: nil)
        effectiveAlgo = "bertEmbedding"
    default:
        fail("Unsupported --algo: \(algoName)")
    }

    let t0 = DispatchTime.now().uptimeNanoseconds
    let params = MLTextClassifier.ModelParameters(validation: .none, algorithm: algorithm, language: .french)
    let classifier = try MLTextClassifier(trainingData: trainingDict, parameters: params)
    let outURL = URL(fileURLWithPath: outPath)
    try? FileManager.default.removeItem(at: outURL)
    try classifier.write(to: outURL)
    let elapsed = Double(DispatchTime.now().uptimeNanoseconds - t0) / 1e9

    let attrs = try FileManager.default.attributesOfItem(atPath: outPath)
    let sizeBytes = (attrs[.size] as? NSNumber)?.intValue ?? 0
    let result: [String: Any] = [
        "algo": algoName,
        "effective_algo": effectiveAlgo,
        "train_s": round(elapsed * 1000.0) / 1000.0,
        "size_bytes": sizeBytes,
        "classes": trainingDict.keys.sorted(),
    ]
    let outData = try JSONSerialization.data(withJSONObject: result, options: [.sortedKeys])
    FileHandle.standardOutput.write(outData)
    FileHandle.standardOutput.write(Data("\n".utf8))
}

func extractNLTags(_ text: String) -> [String: [String]] {
    let tagger = NLTagger(tagSchemes: [.lexicalClass, .nameType, .lemma])
    tagger.string = text
    let fullRange = text.startIndex..<text.endIndex
    tagger.setLanguage(.french, range: fullRange)

    var lemmas: [String] = []
    var properNouns: [String] = []
    var commonNouns: [String] = []
    var verbs: [String] = []

    let options: NLTagger.Options = [.omitPunctuation, .omitWhitespace, .joinNames]
    tagger.enumerateTags(in: fullRange, unit: .word, scheme: .nameType, options: options) { nameTag, tokenRange in
        let token = String(text[tokenRange])
        if let nameTag, [.personalName, .placeName, .organizationName].contains(nameTag) {
            properNouns.append(token)
        }
        return true
    }

    let wordOptions: NLTagger.Options = [.omitPunctuation, .omitWhitespace]
    let properSet = Set(properNouns.map { $0.lowercased() })
    tagger.enumerateTags(in: fullRange, unit: .word, scheme: .lexicalClass, options: wordOptions) { lexTag, tokenRange in
        let token = String(text[tokenRange])
        let (lemmaTag, _) = tagger.tag(at: tokenRange.lowerBound, unit: .word, scheme: .lemma)
        let lemma = (lemmaTag?.rawValue ?? token).lowercased()
        lemmas.append(lemma)
        if lexTag == .noun && !properSet.contains(token.lowercased()) {
            commonNouns.append(token)
        } else if lexTag == .verb {
            verbs.append(lemma)
        }
        return true
    }
    return [
        "lemmas": lemmas,
        "proper_nouns": properNouns,
        "common_nouns": commonNouns,
        "verbs": verbs,
    ]
}

func runPredict(_ args: [String]) throws {
    guard let modelPath = argValue("--model", in: args) else {
        fail("Usage: coreml_filter predict --model MODEL.mlmodel")
    }
    let modelURL = URL(fileURLWithPath: modelPath)
    let compiledURL = try MLModel.compileModel(at: modelURL)
    defer { try? FileManager.default.removeItem(at: compiledURL) }

    let mlModel = try MLModel(contentsOf: compiledURL)
    let nlModel = try NLModel(mlModel: mlModel)

    let inputData = FileHandle.standardInput.readDataToEndOfFile()
    guard let texts = try JSONSerialization.jsonObject(with: inputData) as? [String] else {
        fail("Expected JSON array of strings on stdin")
    }

    var results: [[String: Any]] = []
    for text in texts {
        let t0 = DispatchTime.now().uptimeNanoseconds
        let label = nlModel.predictedLabel(for: text) ?? "other"
        let hypotheses = nlModel.predictedLabelHypotheses(for: text, maximumCount: 6)
        let predictMs = Double(DispatchTime.now().uptimeNanoseconds - t0) / 1e6
        let nlTags = extractNLTags(text)
        results.append([
            "text": text,
            "label": label,
            "hypotheses": hypotheses,
            "predict_ms": round(predictMs * 1000.0) / 1000.0,
            "nl_tags": nlTags,
        ])
    }
    let outData = try JSONSerialization.data(withJSONObject: results, options: [.sortedKeys])
    FileHandle.standardOutput.write(outData)
    FileHandle.standardOutput.write(Data("\n".utf8))
}

let args = Array(CommandLine.arguments.dropFirst())
guard let cmd = args.first else {
    fail("Usage: coreml_filter <train|predict> ...")
}
do {
    if cmd == "train" {
        try runTrain(Array(args.dropFirst()))
    } else if cmd == "predict" {
        try runPredict(Array(args.dropFirst()))
    } else {
        fail("Unknown subcommand: \(cmd)")
    }
} catch {
    fail("Error: \(error)")
}
