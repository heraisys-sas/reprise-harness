import SwiftUI
import AppKit

// #462 : logo de Reprise (design system Reprise). Un cercle tracé dans le sens horaire
// qui se termine par une fiche électrique française (type E, deux broches rondes) au lieu
// d'une flèche. Dans les titres on écrit « Re » + la marque, qui se lit « prise » ;
// le libellé VoiceOver reste « Reprise ».
enum RepriseBrand {
    // Géométrie dans un carré de 64 unités, identique aux SVG du design system.
    static let unit: CGFloat = 64
    private static let center = CGPoint(x: 34, y: 35.5)
    private static let radius: CGFloat = 18.5
    private static let strokeWidth: CGFloat = 6
    private static let startAngle: CGFloat = 45   // degrés, sens horaire depuis midi
    private static let endAngle: CGFloat = 302

    // Contour plein de la marque (trait du cercle + fiche) dans l'espace 64 × 64, axe y vers le bas.
    static let unitPath: CGPath = {
        let arc = CGMutablePath()
        // Angle « depuis midi, sens horaire » → angle trigonométrique en repère y vers le bas.
        arc.addArc(center: center, radius: radius,
                   startAngle: (startAngle - 90) * .pi / 180, endAngle: (endAngle - 90) * .pi / 180,
                   clockwise: false)
        let stroke = arc.copy(strokingWithWidth: strokeWidth, lineCap: .round, lineJoin: .round, miterLimit: 10)
        let path = CGMutablePath()
        let end = arc.currentPoint
        let rad = endAngle * .pi / 180
        // Repère local au bout du trait : x le long de la tangente horaire, y en travers.
        let local = CGAffineTransform(translationX: end.x, y: end.y)
            .rotated(by: atan2(sin(rad), cos(rad)))
        func rounded(_ rect: CGRect, _ r: CGFloat) {
            path.addPath(CGPath(roundedRect: rect, cornerWidth: r, cornerHeight: r, transform: nil), transform: local)
        }
        path.addRect(CGRect(x: -0.5, y: -strokeWidth / 2, width: 3, height: strokeWidth), transform: local) // cordon
        rounded(CGRect(x: 2, y: -7.5, width: 9, height: 15), 3)          // corps de la fiche
        rounded(CGRect(x: 10, y: -6.5, width: 1.6, height: 13), 0.8)     // collerette
        for offset: CGFloat in [-3.7, 3.7] {                              // deux broches rondes
            rounded(CGRect(x: 11, y: offset - 1.3, width: 6.2, height: 2.6), 1.3)
        }
        // Union : les contours se chevauchent avec des orientations différentes ;
        // remplis tels quels (règle non nulle), ils laisseraient des trous.
        return stroke.union(path)
    }()

    // Image de barre de menus : noire, marquée template pour que macOS la teinte.
    static func menuBarImage(side: CGFloat = 18) -> NSImage {
        let image = NSImage(size: NSSize(width: side, height: side), flipped: true) { rect in
            guard let context = NSGraphicsContext.current?.cgContext else { return false }
            let scale = rect.width / unit
            var transform = CGAffineTransform(scaleX: scale, y: scale)
            guard let scaled = unitPath.copy(using: &transform) else { return false }
            context.addPath(scaled)
            context.setFillColor(NSColor.black.cgColor)
            context.fillPath()
            return true
        }
        image.isTemplate = true
        image.accessibilityDescription = "Reprise"
        return image
    }

    // Icône d'application : marque blanche sur un carré arrondi couleur d'accent (design system).
    static func appIconImage(side: CGFloat = 512) -> NSImage {
        NSImage(size: NSSize(width: side, height: side), flipped: true) { rect in
            guard let context = NSGraphicsContext.current?.cgContext else { return false }
            let s = rect.width / unit
            let tile = CGRect(x: 2 * s, y: 2 * s, width: 60 * s, height: 60 * s)
            context.addPath(CGPath(roundedRect: tile, cornerWidth: 13.5 * s, cornerHeight: 13.5 * s, transform: nil))
            context.setFillColor(NSColor(srgbRed: 0, green: 0x7a / 255.0, blue: 1, alpha: 1).cgColor)
            context.fillPath()
            var transform = CGAffineTransform(translationX: 8.6 * s, y: 8.2 * s).scaledBy(x: 0.74 * s, y: 0.74 * s)
            guard let mark = unitPath.copy(using: &transform) else { return false }
            context.addPath(mark)
            context.setFillColor(NSColor.white.cgColor)
            context.fillPath()
            return true
        }
    }
}

// La marque seule, couleur du texte. Couleur explicite, pas `.primary` : sur une Surface en
// `.glassEffect` (Liquid Glass), une forme remplie d'une couleur sémantique est rendue en
// vibrance, donc pâle, alors que le texte voisin reste foncé (capture du 20/12, #462).
struct RepriseMark: View {
    @Environment(\.colorScheme) private var scheme
    var body: some View {
        RepriseMarkShape()
            .fill(scheme == .dark ? Color(white: 0.93) : Color(white: 0.11))
            .aspectRatio(1, contentMode: .fit).accessibilityLabel("Reprise")
    }
}

struct RepriseMarkShape: Shape {
    func path(in rect: CGRect) -> Path {
        let side = min(rect.width, rect.height)
        let scale = side / RepriseBrand.unit
        let transform = CGAffineTransform(translationX: rect.midX - side / 2, y: rect.midY - side / 2)
            .scaledBy(x: scale, y: scale)
        return Path(RepriseBrand.unitPath).applying(transform)
    }
}

// Le logotype des titres : « Re » + la marque posée sur la ligne de base,
// son cercle à la hauteur des capitales, collée au « e ».
struct RepriseWordmark: View {
    var size: CGFloat = 17
    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 0) {
            Text("Re").font(.system(size: size, weight: .semibold))
            RepriseMark()
                .frame(width: size * 1.07, height: size * 1.07)
                // Le bas du cercle (57/64 de la hauteur) se pose sur la ligne de base.
                .alignmentGuide(.firstTextBaseline) { d in d.height * 57 / 64 }
                .padding(.leading, -size * 0.13)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Reprise")
    }
}
