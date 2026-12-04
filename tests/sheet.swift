// swift sheet.swift out.png a.pdf b.pdf ... : draws every page of the PDFs side by side, one row per PDF.
import AppKit
let args = Array(CommandLine.arguments.dropFirst())
let outPath = args[0]
let docs = args.dropFirst().compactMap { CGPDFDocument(URL(fileURLWithPath: $0) as CFURL) }
let cw: CGFloat = 144, ch: CGFloat = 216, gap: CGFloat = 8
let cols = docs.map { $0.numberOfPages }.max() ?? 1
let W = Int(CGFloat(cols) * (cw + gap) + gap), H = Int(CGFloat(docs.count) * (ch + gap) + gap)
let ctx = CGContext(data: nil, width: W, height: H, bitsPerComponent: 8, bytesPerRow: 0,
                    space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
ctx.setFillColor(gray: 0.55, alpha: 1); ctx.fill(CGRect(x: 0, y: 0, width: W, height: H))
for (r, d) in docs.enumerated() {
    for i in 1...d.numberOfPages {
        let p = d.page(at: i)!
        let cell = CGRect(x: gap + CGFloat(i - 1) * (cw + gap), y: CGFloat(H) - CGFloat(r + 1) * (ch + gap), width: cw, height: ch)
        ctx.setFillColor(gray: 1, alpha: 1); ctx.fill(cell)
        ctx.saveGState(); ctx.concatenate(p.getDrawingTransform(.mediaBox, rect: cell, rotate: 0, preserveAspectRatio: true))
        ctx.drawPDFPage(p); ctx.restoreGState()
    }
}
let rep = NSBitmapImageRep(cgImage: ctx.makeImage()!)
try! rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: outPath))
