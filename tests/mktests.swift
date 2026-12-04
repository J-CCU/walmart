// Makes the synthetic test PDFs used by run_tests.sh:
//   swift mktests.swift <outdir> <label.pdf> <slip.pdf> <combined.pdf>
// Everything is built from Walmart's own sample PDFs, so nothing here is stored with customer details.
import CoreGraphics
import CoreText
import Foundation

let a = CommandLine.arguments
let out = a[1]
let label = CGPDFDocument(URL(fileURLWithPath: a[2]) as CFURL)!.page(at: 1)!
let slip = CGPDFDocument(URL(fileURLWithPath: a[3]) as CFURL)!.page(at: 1)!
let combined = CGPDFDocument(URL(fileURLWithPath: a[4]) as CFURL)!.page(at: 1)!

func make(_ name: String, _ size: CGSize, aux: [String: Any]? = nil, _ draw: (CGContext) -> Void) {
    var box = CGRect(origin: .zero, size: size)
    let c = CGContext(URL(fileURLWithPath: out + "/" + name) as CFURL, mediaBox: &box, nil)!
    c.beginPDFPage(aux as CFDictionary?); draw(c); c.endPDFPage(); c.closePDF()
}
func put(_ c: CGContext, _ p: CGPDFPage, x: CGFloat, y: CGFloat, sx: CGFloat = 1, sy: CGFloat = 1, rot: CGFloat = 0) {
    c.saveGState(); c.translateBy(x: x, y: y); c.rotate(by: rot); c.scaleBy(x: sx, y: sy); c.drawPDFPage(p); c.restoreGState()
}
func text(_ c: CGContext, _ s: String, x: CGFloat, y: CGFloat, size: CGFloat = 14) {
    let font = CTFontCreateWithName("Helvetica" as CFString, size, nil)
    let line = CTLineCreateWithAttributedString(NSAttributedString(string: s, attributes: [.init(kCTFontAttributeName as String): font]))
    c.textPosition = CGPoint(x: x, y: y); CTLineDraw(line, c)
}
func setRotate(_ name: String, _ degrees: Int) {
    let path = out + "/" + name
    var s = String(data: try! Data(contentsOf: URL(fileURLWithPath: path)), encoding: .isoLatin1)!
    if let r = s.range(of: "/Type /Page") { s.replaceSubrange(r, with: "/Type /Page /Rotate \(degrees)") }
    try! s.data(using: .isoLatin1)!.write(to: URL(fileURLWithPath: path))
}

let letter = CGSize(width: 612, height: 792)

// Walmart's landscape option: label left, slip right.
make("A-landscape.pdf", CGSize(width: 792, height: 612)) { c in put(c, label, x: 36, y: 90); put(c, slip, x: 400, y: 150, sx: 0.6, sy: 0.6) }
// Label drawn sideways on the page.
make("B-rotated-label.pdf", letter) { c in put(c, label, x: 522, y: 400, rot: .pi / 2); put(c, slip, x: 100, y: 20, sx: 0.6, sy: 0.45) }
// Two labels, no slip.
make("C-two-labels.pdf", letter) { c in put(c, label, x: 10, y: 300); put(c, label, x: 314, y: 300) }
// Not Walmart's layout: label blown up to 1.5x.
make("D-not-walmart.pdf", letter) { c in put(c, label, x: 50, y: 50, sx: 1.5, sy: 1.5) }
// Blank.
make("E-blank.pdf", letter) { _ in }
// 4 x 6.75 label (stretched) with a slip.
make("F-tall-label.pdf", letter) { c in put(c, label, x: 165, y: 300, sy: 486.0 / 432.0); put(c, slip, x: 165, y: 0, sx: 0.45, sy: 0.37) }
// Walmart's combined page with /Rotate 90, 180 and 270.
for deg in [90, 180, 270] { make("G-rotate-\(deg).pdf", letter) { c in put(c, combined, x: 0, y: 0) }; setRotate("G-rotate-\(deg).pdf", deg) }
// Walmart's combined page with a crop box that doesn't start at 0,0.
make("H-cropbox.pdf", CGSize(width: 712, height: 892),
     aux: [kCGPDFContextCropBox as String: CGRect(x: 100, y: 100, width: 612, height: 792) as NSValue]) { c in put(c, combined, x: 100, y: 100) }
// Walmart's combined page shrunk to 90% (as a print window might).
make("I-scaled-90.pdf", letter) { c in put(c, combined, x: 30.6, y: 39.6, sx: 0.9, sy: 0.9) }
// Walmart's combined page shrunk onto a 4x6 page (print window with 4x6 paper selected).
make("J-on-4x6.pdf", CGSize(width: 288, height: 432)) { c in put(c, combined, x: 0, y: 30, sx: 288.0 / 612.0, sy: 288.0 / 612.0) }
// A Walmart receipt/statement: mentions Walmart, no packing slip.
make("K-receipt.pdf", letter) { c in text(c, "Walmart receipt - thank you for shopping at Walmart", x: 50, y: 700); text(c, "Total $12.34", x: 50, y: 670) }
// Some other company's 4x6 label (vector text, no picture).
make("L-other-4x6.pdf", CGSize(width: 288, height: 432)) { c in text(c, "UPS GROUND  1Z999AA10123456784", x: 10, y: 400, size: 12) }
// Label drawn on top of the packing slip.
make("M-overlap.pdf", letter) { c in put(c, slip, x: 165, y: 0, sx: 0.45, sy: 0.425); put(c, label, x: 165, y: 100) }
// Mirrored label.
make("N-mirror.pdf", letter) { c in put(c, slip, x: 165, y: 0, sx: 0.45, sy: 0.425); put(c, label, x: 165, y: 780, sy: -1) }
// Two labels and a packing slip on one page.
make("O-two-labels-slip.pdf", letter) { c in
    put(c, label, x: 10, y: 350); put(c, label, x: 314, y: 350); put(c, slip, x: 165, y: 0, sx: 0.45, sy: 0.425) }
// Two labels at almost the same height: left one must come first.
make("P-row-order.pdf", letter) { c in put(c, label, x: 314, y: 300); put(c, label, x: 10, y: 300.5) }

// ---- second review cases
// Combined page shrunk to 37% on 4x6 paper (label too small to trust) -> must stop.
make("Q-tiny-on-4x6.pdf", CGSize(width: 288, height: 432)) { c in put(c, combined, x: 30, y: 60, sx: 0.37, sy: 0.37) }
// Two orders on one sheet (2-up) -> must stop.
make("R-two-up.pdf", letter) { c in put(c, combined, x: 0, y: 396, sx: 0.5, sy: 0.5); put(c, combined, x: 306, y: 396, sx: 0.5, sy: 0.5) }
// Page 1 label + slip, page 2 slip only -> must stop (out of step).
do {
    var box = CGRect(origin: .zero, size: letter)
    let c = CGContext(URL(fileURLWithPath: out + "/S-mixed.pdf") as CFURL, mediaBox: &box, nil)!
    c.beginPDFPage(nil); put(c, combined, x: 0, y: 0); c.endPDFPage()
    c.beginPDFPage(nil); put(c, slip, x: 0, y: 0); c.endPDFPage()
    c.closePDF()
}
// Label rotated onto 6x4 paper (a 4x6 label page laid sideways) -> label upright, full size.
make("U-label-on-6x4.pdf", CGSize(width: 432, height: 288)) { c in put(c, label, x: 432, y: 0, rot: .pi / 2) }
// Label upside down on its own 4x6 page -> label upright.
make("V-label-180.pdf", CGSize(width: 288, height: 432)) { c in put(c, label, x: 288, y: 432, rot: .pi) }
// Combined page laid sideways onto 6x4 paper by a print window -> label and slip upright.
make("W-combined-on-6x4.pdf", CGSize(width: 432, height: 288)) { c in put(c, combined, x: 432, y: 0, sx: 432.0 / 792.0, sy: 432.0 / 792.0, rot: .pi / 2) }
// Combined page turned upside down -> both upright.
make("X-combined-180.pdf", letter) { c in put(c, combined, x: 612, y: 792, rot: .pi) }

// ---- third review cases
// A 6x4 block whose label picture is turned inside it, placed on a letter page with a slip -> label upright.
do {
    let sideways = CGPDFDocument(URL(fileURLWithPath: out + "/U-label-on-6x4.pdf") as CFURL)!.page(at: 1)!
    make("Y-sideways-block.pdf", letter) { c in put(c, slip, x: 165, y: 0, sx: 0.45, sy: 0.425); put(c, sideways, x: 90, y: 420) }
}
// A label drawn as text (not a picture) next to a Walmart slip -> must stop.
make("Z-text-label.pdf", letter) { c in
    put(c, slip, x: 165, y: 0, sx: 0.45, sy: 0.425)
    text(c, "USPS PRIORITY MAIL", x: 180, y: 700, size: 20); text(c, "TRACKING 9400 1000 0000", x: 180, y: 670, size: 20) }
// A mirrored packing slip -> must stop.
make("ZM-mirrored-slip.pdf", letter) { c in put(c, combined, x: 0, y: 0); c.setFillColor(gray: 1, alpha: 1); c.fill(CGRect(x: 0, y: 0, width: 612, height: 345))
    put(c, slip, x: 440, y: 0, sx: -0.45, sy: 0.425) }
// Walmart combined page whose slip is missing a word -> auto-print must warn, not stay silent.
make("ZB-slip-missing-word.pdf", letter) { c in
    put(c, label, x: 165, y: 348)
    text(c, "Walmart Marketplace  Order #: 200015514430348", x: 180, y: 300, size: 9)
    text(c, "Order Date: 2026-12-03   Ship to: Someone", x: 180, y: 285, size: 9)
    text(c, "QTY  Item Number  Description", x: 180, y: 270, size: 9) }
