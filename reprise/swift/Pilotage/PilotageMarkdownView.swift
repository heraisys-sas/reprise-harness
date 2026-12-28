import SwiftUI

/// Réponse mise en forme : titres, listes, tableaux, citations et code.
struct PilotageMarkdownView: View {
    let blocks: [PilotageBlock]

    init(_ text: String) { blocks = PilotageMarkdown.blocks(text) }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            ForEach(blocks.indices, id: \.self) { PilotageBlockView(block: blocks[$0]) }
        }
        .textSelection(.enabled)
    }

    static func inline(_ text: String) -> AttributedString {
        (try? AttributedString(markdown: text, options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace))) ?? AttributedString(text)
    }
}

struct PilotageBlockView: View {
    let block: PilotageBlock

    var body: some View {
        switch block {
        case .heading(let level, let text):
            Text(PilotageMarkdownView.inline(text))
                .font(level == 1 ? .title2 : level == 2 ? .title3 : .headline)
                .bold()
                .padding(.top, 4)
                .accessibilityAddTraits(.isHeader)
        case .paragraph(let text):
            Text(PilotageMarkdownView.inline(text)).lineSpacing(3)
        case .list(let items):
            VStack(alignment: .leading, spacing: 5) {
                ForEach(items.indices, id: \.self) { index in
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Text(items[index].marker).monospacedDigit().foregroundStyle(.secondary)
                        Text(PilotageMarkdownView.inline(items[index].text)).lineSpacing(3)
                    }
                    .padding(.leading, Double(items[index].level) * 18)
                    .accessibilityElement(children: .combine)
                }
            }
        case .code(let code):
            PilotageCodeView(code: code)
        case .quote(let text):
            Text(PilotageMarkdownView.inline(text))
                .foregroundStyle(.secondary)
                .padding(.leading, 12)
                .overlay(alignment: .leading) { Rectangle().fill(.tertiary).frame(width: 3) }
        case .table(let rows):
            ScrollView(.horizontal) {
                Grid(alignment: .topLeading, horizontalSpacing: 18, verticalSpacing: 6) {
                    ForEach(rows.indices, id: \.self) { row in
                        GridRow {
                            ForEach(rows[row].indices, id: \.self) { column in
                                Text(PilotageMarkdownView.inline(rows[row][column])).fontWeight(row == 0 ? .bold : nil)
                            }
                        }
                        if row == 0 { Divider() }
                    }
                }
            }
        case .rule:
            Divider()
        }
    }
}

struct PilotageCodeView: View {
    let code: String

    var body: some View {
        ScrollView(.horizontal) {
            Text(code).font(.callout.monospaced()).padding(12)
        }
        .background(.quaternary.opacity(0.5), in: .rect(cornerRadius: 8))
        .overlay(alignment: .topTrailing) { PilotageCopyButton(text: code, title: "Copier le code").labelStyle(.iconOnly).padding(6) }
    }
}

struct PilotageCopyButton: View {
    let text: String
    let title: String
    @State private var copied = false

    var body: some View {
        Button(copied ? "Copié" : title, systemImage: copied ? "checkmark" : "doc.on.doc", action: copy)
            .buttonStyle(.borderless)
            .help(title)
            .task(id: copied) {
                guard copied else { return }
                try? await Task.sleep(for: .seconds(2))
                copied = false
            }
    }

    private func copy() {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
        copied = true
    }
}
