import Foundation
import NaturalLanguage

// One vector space per index: the multilingual Latin-script contextual model
// (same modelIdentifier for fr and en), mean-pooled over its tokens.
// Text longer than maximumSequenceLength is split on the model's own token
// boundaries (overlap of 32 tokens): no text is silently dropped, up to 32 chunks.
let overlap = 32, maxChunks = 32
let input = FileHandle.standardInput.readDataToEndOfFile()
guard let values = (try? JSONSerialization.jsonObject(with: input)) as? [String] else {
    FileHandle.standardOutput.write(Data("[]".utf8))
    exit(1)
}
let model = NLContextualEmbedding(script: .latin)
let ready: Bool = {
    guard let model, model.hasAvailableAssets else { return false }
    return (try? model.load()) != nil
}()

func embed(_ model: NLContextualEmbedding, _ text: String) -> (vectors: [[Double]], tokens: [Int]) {
    var vectors: [[Double]] = [], tokens: [Int] = []
    var start = text.startIndex
    while start < text.endIndex, vectors.count < maxChunks {
        let part = String(text[start...])
        guard let result = try? model.embeddingResult(for: part, language: nil) else { break }
        var sum = [Double](repeating: 0, count: model.dimension)
        var ranges: [Range<String.Index>] = []
        result.enumerateTokenVectors(in: part.startIndex..<part.endIndex) { vector, range in
            for i in 0..<min(vector.count, sum.count) { sum[i] += vector[i] }
            ranges.append(range)
            return true
        }
        guard !ranges.isEmpty else { break }
        vectors.append(sum.map { $0 / Double(ranges.count) })
        tokens.append(ranges.count)
        // The model stops at maximumSequenceLength: continue only if text remains uncovered.
        let covered = ranges.map(\.upperBound).max() ?? part.endIndex
        guard ranges.count > overlap, !part[covered...].allSatisfy(\.isWhitespace) else { break }
        let next = part.distance(from: part.startIndex, to: ranges[ranges.count - overlap].lowerBound)
        guard next > 0 else { break }
        start = text.index(start, offsetBy: next)
    }
    return (vectors, tokens)
}

var output: [[String: Any]] = []
for text in values.prefix(100) {
    guard ready, let model else { output.append(["chunks": NSNull()]); continue }
    let (vectors, tokens) = embed(model, text)
    output.append(vectors.isEmpty ? ["chunks": NSNull()] : [
        "model": model.modelIdentifier, "revision": model.revision, "dimension": model.dimension,
        "max_tokens": model.maximumSequenceLength, "tokens": tokens, "chunks": vectors,
    ])
}
FileHandle.standardOutput.write((try? JSONSerialization.data(withJSONObject: output)) ?? Data("[]".utf8))
