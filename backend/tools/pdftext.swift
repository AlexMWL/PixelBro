// Prints the text of a PDF (page by page) using macOS PDFKit. Used by backend/library.py to index uploads.
import Foundation
import PDFKit

guard CommandLine.arguments.count == 2 else {
    FileHandle.standardError.write("usage: pdftext <file.pdf>\n".data(using: .utf8)!)
    exit(2)
}
guard let doc = PDFDocument(url: URL(fileURLWithPath: CommandLine.arguments[1])) else {
    FileHandle.standardError.write("Couldn't open that PDF.\n".data(using: .utf8)!)
    exit(1)
}
if doc.isLocked {
    FileHandle.standardError.write("That PDF is password-protected.\n".data(using: .utf8)!)
    exit(1)
}
var out = ""
for i in 0..<doc.pageCount {
    if let text = doc.page(at: i)?.string, !text.isEmpty {
        out += text + "\n\n"
    }
}
FileHandle.standardOutput.write(out.data(using: .utf8)!)
