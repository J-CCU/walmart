// Prints every page's size as WxH points: swift pagesize.swift file.pdf
import CoreGraphics
import Foundation
let doc = CGPDFDocument(URL(fileURLWithPath: CommandLine.arguments[1]) as CFURL)!
var sizes = Set<String>()
for i in 1...doc.numberOfPages { let r = doc.page(at: i)!.getBoxRect(.mediaBox); sizes.insert("\(Int(r.width))x\(Int(r.height))") }
print(sizes.sorted().joined(separator: ","))
