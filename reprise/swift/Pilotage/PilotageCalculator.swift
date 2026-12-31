import Foundation

// Calculatrice du Pilotage : arithmétique décimale exacte, sans modèle. Testée seule par
// tests/swift/pilotage_core_main.swift. Une écriture non comprise rend nil, jamais un à-peu-près.

struct PilotageCalculation: Equatable, Sendable {
    let expression: String  // telle que comprise, réécrite à la française
    let value: Decimal
    let exact: Bool
    /// Nombres posés dans l'opération, en valeur absolue.
    let operands: [Decimal]

    var result: String { PilotageCalculator.format(value, exact: exact) }
    var text: String { "\(expression) \(exact ? "=" : "≈") \(result)" }
}

enum PilotageCalculator {
    static let maximumLength = 200

    // MARK: Question entière

    private static let openings = ["peux-tu calculer", "quel est le résultat de", "combien ça fait", "ça fait combien", "combien font",
                                   "combien fait", "calcule-moi", "calculer", "calcule", "combien"]
    private static let endings = ["s'il te plaît", "s'il vous plaît", "stp", "svp", "?", "=", ".", "!"]

    /// Le calcul, si la question n'est rien d'autre. « 28/12 » ou « 10-12 » seuls peuvent être une date
    /// ou un intervalle : ils ne sont calculés que si la question le demande.
    static func direct(_ question: String) -> PilotageCalculation? {
        var text = question.lowercased().replacingOccurrences(of: "’", with: "'").trimmingCharacters(in: .whitespacesAndNewlines)
        var asked = false
        if let opening = openings.first(where: { text.hasPrefix($0) }) {
            text = String(text.dropFirst(opening.count)).trimmingCharacters(in: CharacterSet(charactersIn: " :"))
            asked = true
        }
        while let ending = endings.first(where: { text.hasSuffix($0) }) {
            asked = asked || ending == "="
            text = String(text.dropLast(ending.count)).trimmingCharacters(in: .whitespaces)
        }
        if !asked, text.allSatisfy({ isDigit($0) || $0 == "/" || $0 == "-" }) { return nil }
        guard let calculation = evaluate(text), calculation.operands.count > 1 else { return nil }
        return calculation
    }

    // MARK: Expression

    /// + − × ÷ ^ %, parenthèses ; « 15 % de 80 » ; « 147 − 20 % » retire 20 % de 147.
    static func evaluate(_ expression: String) -> PilotageCalculation? {
        guard expression.count <= maximumLength, let tokens = tokenize(expression), !tokens.isEmpty else { return nil }
        var parser = Parser(tokens: tokens)
        guard let value = parser.sum(), parser.index == tokens.count, !value.isNaN else { return nil }
        let operands = tokens.compactMap { if case .number(let number) = $0 { number } else { nil } }
        return PilotageCalculation(expression: write(tokens), value: value, exact: parser.exact, operands: operands)
    }

    private enum Token: Equatable {
        case number(Decimal)
        case symbol(Character)  // + - * / ^ % ( )
    }

    private static let symbols: [Character: Character] = [
        "+": "+", "-": "-", "−": "-", "–": "-", "*": "*", "×": "*", "·": "*", "x": "*", "X": "*",
        "/": "/", "÷": "/", "^": "^", "%": "%", "(": "(", ")": ")",
    ]

    private static func tokenize(_ expression: String) -> [Token]? {
        let characters = Array(expression.replacingOccurrences(of: "**", with: "^"))
        var tokens: [Token] = []
        var index = 0
        while index < characters.count {
            let character = characters[index]
            if character.isWhitespace {
                index += 1
            } else if isDigit(character) {
                guard let number = readNumber(characters, &index) else { return nil }
                tokens.append(.number(number))
            } else if let symbol = symbols[character] {
                tokens.append(.symbol(symbol))
                index += 1
            } else if tokens.last == .symbol("%"), String(characters[index...].prefix(3)).lowercased() == "de " {
                tokens.append(.symbol("*"))
                index += 3
            } else {
                return nil
            }
        }
        return tokens
    }

    private struct Parser {
        let tokens: [Token]
        var index = 0
        var exact = true

        private func at(_ symbols: Character...) -> Character? {
            guard index < tokens.count, case .symbol(let symbol) = tokens[index], symbols.contains(symbol) else { return nil }
            return symbol
        }

        /// Decimal garde 38 chiffres : au-delà, le résultat est annoncé comme arrondi.
        private mutating func checked(_ value: Decimal) -> Decimal? {
            guard !value.isNaN else { return nil }
            if value.significand.description.count >= 38 { exact = false }
            return value
        }

        private mutating func divide(_ left: Decimal, by right: Decimal) -> Decimal? {
            guard right != 0 else { return nil }
            let quotient = left / right
            if quotient * right != left { exact = false }
            return checked(quotient)
        }

        mutating func sum() -> Decimal? {
            guard var left = product() else { return nil }
            while let sign = at("+", "-") {
                index += 1
                let start = index
                guard var right = product() else { return nil }
                // « … − 20 % » : un pourcentage seul porte sur ce qui précède.
                if index == start + 2, tokens[start + 1] == .symbol("%") {
                    guard let share = checked(left * right) else { return nil }
                    right = share
                }
                guard let total = checked(sign == "+" ? left + right : left - right) else { return nil }
                left = total
            }
            return left
        }

        private mutating func product() -> Decimal? {
            guard var left = signed() else { return nil }
            while let sign = at("*", "/") {
                index += 1
                guard let right = signed(), let next = sign == "*" ? checked(left * right) : divide(left, by: right) else { return nil }
                left = next
            }
            return left
        }

        private mutating func signed() -> Decimal? {
            guard let sign = at("+", "-") else { return power() }
            index += 1
            guard let value = signed() else { return nil }
            return sign == "-" ? -value : value
        }

        private mutating func power() -> Decimal? {
            guard let base = percent() else { return nil }
            guard at("^") != nil else { return base }
            index += 1
            guard let exponent = signed(), abs(exponent) <= 1000 else { return nil }
            let times = NSDecimalNumber(decimal: exponent).intValue
            guard Decimal(times) == exponent else { return nil }
            var value = Decimal(1)
            for _ in 0..<abs(times) {
                guard let next = checked(value * base) else { return nil }
                value = next
            }
            return times < 0 ? divide(1, by: value) : value
        }

        private mutating func percent() -> Decimal? {
            guard let value = atom() else { return nil }
            guard at("%") != nil else { return value }
            index += 1
            return checked(value / 100)
        }

        private mutating func atom() -> Decimal? {
            guard index < tokens.count else { return nil }
            if case .number(let number) = tokens[index] {
                index += 1
                return number
            }
            guard at("(") != nil else { return nil }
            index += 1
            guard let value = sum(), at(")") != nil else { return nil }
            index += 1
            return value
        }
    }

    // MARK: Nombres

    private static func isDigit(_ character: Character) -> Bool { ("0"..."9").contains(character) }

    /// « 1 234,56 » ou « 1234.56 ». `index` est sur un chiffre.
    private static func readNumber(_ characters: [Character], _ index: inout Int) -> Decimal? {
        func digits(from start: Int) -> Int {
            var end = start
            while end < characters.count, isDigit(characters[end]) { end += 1 }
            return end - start
        }
        var count = digits(from: index)
        var text = String(characters[index..<index + count])
        index += count
        if count <= 3 {
            while index < characters.count, characters[index].isWhitespace, !characters[index].isNewline, digits(from: index + 1) == 3 {
                text += String(characters[index + 1..<index + 4])
                index += 4
            }
        }
        if index < characters.count, characters[index] == "," || characters[index] == "." {
            count = digits(from: index + 1)
            if count > 0 {
                text += "." + String(characters[index + 1..<index + 1 + count])
                index += 1 + count
            }
        }
        return Decimal(string: text, locale: Locale(identifier: "en_US_POSIX"))
    }

    private static func write(_ tokens: [Token]) -> String {
        var text = ""
        for (index, token) in tokens.enumerated() {
            switch token {
            case .number(let number): text += format(number, exact: true)
            case .symbol("%"): text += "\u{202F}%"
            case .symbol(let symbol) where "()^".contains(symbol): text.append(symbol)
            case .symbol(let symbol):
                let sign = ["-": "−", "*": "×", "/": "÷"][symbol] ?? String(symbol)
                text += isSign(at: index, in: tokens) ? sign : " \(sign) "
            }
        }
        return text
    }

    /// Un « − » qui change le signe d'un nombre, et non une soustraction.
    private static func isSign(at index: Int, in tokens: [Token]) -> Bool {
        guard index > 0, case .symbol(let before) = tokens[index - 1] else { return index == 0 }
        return before != ")" && before != "%"
    }

    /// Écriture française. Un résultat arrondi garde au moins dix décimales.
    static func format(_ value: Decimal, exact: Bool) -> String {
        var shown = value
        if !exact {
            var scale = 10
            shown = rounded(value, to: scale)
            while value != 0, shown.significand.description.count < 6, scale < 120 {
                scale += 10
                let finer = rounded(value, to: scale)
                if finer == shown, shown != 0 { break }
                shown = finer
            }
        }
        let parts = shown.description.replacingOccurrences(of: "-", with: "").split(separator: ".")
        var whole = ""
        for (index, digit) in parts[0].enumerated() {
            if index > 0, (parts[0].count - index) % 3 == 0 { whole.append("\u{202F}") }
            whole.append(digit)
        }
        return (shown < 0 ? "−" : "") + whole + (parts.count > 1 ? "," + parts[1] : "")
    }

    private static func rounded(_ value: Decimal, to scale: Int) -> Decimal {
        var source = value, target = Decimal()
        NSDecimalRound(&target, &source, scale, .plain)
        return target
    }

    // MARK: Contrôle d'une réponse du modèle

    /// Nombres d'un texte, en valeur absolue ; ni « ASI1 », ni les numéros d'une liste.
    static func numbers(in text: String) -> [Decimal] {
        text.split(whereSeparator: \.isNewline).flatMap { line -> [Decimal] in
            let characters = Array(line)
            var found: [Decimal] = []
            var index = 0
            while index < characters.count {
                guard isDigit(characters[index]) else { index += 1; continue }
                let start = index
                let number = readNumber(characters, &index)
                let named = start > 0 && characters[start - 1].isLetter
                let listed = characters[..<start].allSatisfy(\.isWhitespace) && index + 1 < characters.count
                    && ".)".contains(characters[index]) && characters[index + 1].isWhitespace
                if let number, !named, !listed { found.append(number) }
            }
            return found
        }
    }

    private static let vocabulary = ["combien", "calcul", "total", "somme", "moyenne", "pourcent", "remise", "prix", "fois", "divis",
                                     "multipli", "double", "triple", "moitié", "tiers", "quart", "racine", "addition", "soustra"]

    /// Faux si la question appelle un calcul et que la réponse contient un nombre qui ne vient ni des
    /// textes fournis, ni de la calculatrice : le modèle l'a calculé ou deviné.
    static func supports(_ answer: String, to question: String, given text: String, calculations: [PilotageCalculation]) -> Bool {
        let asked = question.lowercased()
        guard !numbers(in: question).isEmpty || vocabulary.contains(where: { asked.contains($0) }) else { return true }
        let known = Set(numbers(in: text) + numbers(in: question) + calculations.flatMap(\.operands))
        return numbers(in: answer).allSatisfy { number in
            known.contains(number) || calculations.contains { gives(number, $0) }
        }
    }

    /// L'opération posée reprend-elle tous les nombres de la question, et eux seuls (1 et 100 servent aux pourcentages) ?
    static func poses(_ calculation: PilotageCalculation, for question: String) -> Bool {
        let asked = Set(numbers(in: question)), used = Set(calculation.operands)
        return calculation.operands.count > 1 && asked.isSubset(of: used) && used.isSubset(of: asked.union([1, 100]))
    }

    /// La réponse donne-t-elle le résultat de ce calcul, arrondi ou non ?
    static func states(_ answer: String, _ calculation: PilotageCalculation) -> Bool {
        numbers(in: answer).contains { gives($0, calculation) }
    }

    private static func gives(_ number: Decimal, _ calculation: PilotageCalculation) -> Bool {
        rounded(abs(calculation.value), to: max(0, -number.exponent)) == number
    }
}
