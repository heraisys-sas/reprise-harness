import Foundation

/// Blocs Markdown d'une réponse. Le gras, l'italique, le code en ligne et les liens restent
/// dans le texte de chaque bloc : AttributedString les met en forme.
enum PilotageBlock: Equatable {
    struct Item: Equatable { var level: Int; var marker: String; var text: String }
    case heading(Int, String)
    case paragraph(String)
    case list([Item])
    case code(String)
    case quote(String)
    case table([[String]])
    case rule
}

enum PilotageMarkdown {
    static func blocks(_ source: String) -> [PilotageBlock] {
        let lines = source.split(omittingEmptySubsequences: false, whereSeparator: \.isNewline).map(String.init)
        var blocks: [PilotageBlock] = []
        var paragraph: [String] = []
        var items: [PilotageBlock.Item] = []
        func flush() {
            if !paragraph.isEmpty { blocks.append(.paragraph(paragraph.joined(separator: "\n"))); paragraph = [] }
            if !items.isEmpty { blocks.append(.list(items)); items = [] }
        }
        var index = 0
        while index < lines.count {
            let line = lines[index]
            let bare = line.trimmingCharacters(in: .whitespaces)
            index += 1
            if let fence = ["```", "~~~"].first(where: { bare.hasPrefix($0) }) {
                flush()
                let indent = line.prefix { $0 == " " || $0 == "\t" }.count
                var code: [String] = []
                while index < lines.count, !lines[index].trimmingCharacters(in: .whitespaces).hasPrefix(fence) {
                    let blank = lines[index].prefix { $0 == " " || $0 == "\t" }.count
                    code.append(String(lines[index].dropFirst(min(indent, blank))))
                    index += 1
                }
                index += 1  // clôture ; absente, le code va jusqu'à la fin
                blocks.append(.code(code.joined(separator: "\n")))
            } else if bare.isEmpty {
                // Une ligne vide entre deux éléments ne coupe pas la liste.
                let next = lines[index...].first { !$0.trimmingCharacters(in: .whitespaces).isEmpty }
                if items.isEmpty || next.flatMap(parsedItem) == nil { flush() }
            } else if let heading = parsedHeading(bare) {
                flush()
                blocks.append(heading)
            } else if isRule(bare) {
                flush()
                blocks.append(.rule)
            } else if let item = parsedItem(line) {
                if !paragraph.isEmpty { flush() }
                items.append(item)
            } else if bare.hasPrefix(">") {
                flush()
                var quote = [unquoted(bare)]
                while index < lines.count {
                    let next = lines[index].trimmingCharacters(in: .whitespaces)
                    guard next.hasPrefix(">") else { break }
                    quote.append(unquoted(next))
                    index += 1
                }
                blocks.append(.quote(quote.joined(separator: "\n")))
            } else if bare.contains("|"), index < lines.count, isTableSeparator(lines[index]) {
                flush()
                var rows = [cells(bare)]
                index += 1
                while index < lines.count, lines[index].contains("|") {
                    rows.append(cells(lines[index].trimmingCharacters(in: .whitespaces)))
                    index += 1
                }
                let width = rows.map(\.count).max() ?? 0
                blocks.append(.table(rows.map { $0 + Array(repeating: "", count: width - $0.count) }))
            } else if !items.isEmpty, line.first == " " || line.first == "\t" {
                items[items.count - 1].text += "\n" + bare
            } else {
                if !items.isEmpty { flush() }
                paragraph.append(bare)
            }
        }
        flush()
        return blocks
    }

    private static func parsedHeading(_ line: String) -> PilotageBlock? {
        let level = line.prefix { $0 == "#" }.count
        let rest = line.dropFirst(level)
        guard (1...6).contains(level), rest.first == " " else { return nil }
        return .heading(level, rest.trimmingCharacters(in: .whitespaces))
    }

    private static func isRule(_ line: String) -> Bool {
        let marks = line.filter { $0 != " " }
        guard marks.count >= 3, let first = marks.first, "-*_".contains(first) else { return false }
        return marks.allSatisfy { $0 == first }
    }

    private static func parsedItem(_ line: String) -> PilotageBlock.Item? {
        let indent = line.prefix { $0 == " " || $0 == "\t" }
        let body = line.dropFirst(indent.count)
        let digits = body.prefix { $0.isASCII && $0.isNumber }
        let marker: Substring
        if let first = body.first, "-*+•".contains(first) {
            marker = body.prefix(1)
        } else if (1...3).contains(digits.count), let end = body.dropFirst(digits.count).first, end == "." || end == ")" {
            marker = body.prefix(digits.count + 1)
        } else {
            return nil
        }
        let rest = body.dropFirst(marker.count)
        guard rest.first == " " || rest.first == "\t" else { return nil }
        var text = rest.trimmingCharacters(in: .whitespaces)
        var shown = digits.isEmpty ? "•" : String(marker)
        for (box, symbol) in [("[ ] ", "☐"), ("[x] ", "☑"), ("[X] ", "☑")] where text.hasPrefix(box) {
            text = String(text.dropFirst(box.count))
            shown = symbol
            break
        }
        let width = indent.reduce(0) { $0 + ($1 == "\t" ? 4 : 1) }
        return .init(level: min(width / 2, 4), marker: shown, text: text)
    }

    private static func unquoted(_ line: String) -> String {
        line.dropFirst().trimmingCharacters(in: .whitespaces)
    }

    private static func isTableSeparator(_ line: String) -> Bool {
        let bare = line.trimmingCharacters(in: .whitespaces)
        return bare.contains("|") && bare.contains("-") && bare.allSatisfy { "|-: ".contains($0) }
    }

    private static func cells(_ line: String) -> [String] {
        var body = Substring(line)
        if body.hasPrefix("|") { body = body.dropFirst() }
        if body.hasSuffix("|") { body = body.dropLast() }
        return body.split(separator: "|", omittingEmptySubsequences: false).map { $0.trimmingCharacters(in: .whitespaces) }
    }
}
