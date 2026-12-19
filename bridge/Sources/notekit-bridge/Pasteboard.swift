import AppKit
import Foundation

/// Converting HTML to rich text and putting it on the pasteboard.
///
/// This is the part that removes Safari from the picture. The previous design
/// rendered HTML in a visible Safari window and drove Cmd+A / Cmd+C, on the
/// stated grounds that headless conversion "does NOT embed data: images (no
/// render engine to load them)". That is true of osascript and false of AppKit:
/// `NSAttributedString(data:options:)` with `.html` decodes base64 images into
/// real attachments, keeps `<a href>` as a live link attribute, builds proper
/// `NSTextTableBlock`s from `<table>`, and parses the unquoted `href=` form that
/// Notes itself emits.
enum Pasteboard {

    static func attributedString(fromHTML html: String) throws -> NSAttributedString {
        guard let data = html.data(using: .utf8) else {
            throw BridgeError("could not encode the HTML as UTF-8")
        }
        let options: [NSAttributedString.DocumentReadingOptionKey: Any] = [
            .documentType: NSAttributedString.DocumentType.html,
            .characterEncoding: String.Encoding.utf8.rawValue,
        ]
        guard let attributed = try? NSAttributedString(
            data: data, options: options, documentAttributes: nil
        ) else {
            throw BridgeError("AppKit could not parse the HTML")
        }
        return attributed
    }

    /// What the conversion produced, so the caller can check before pasting.
    static func describe(_ attributed: NSAttributedString) -> [String: Any] {
        let whole = NSRange(location: 0, length: attributed.length)
        var attachments = 0
        var attachmentsWithBytes = 0
        var links = 0
        var tableCells = 0

        attributed.enumerateAttribute(.attachment, in: whole) { value, _, _ in
            guard let item = value as? NSTextAttachment else { return }
            attachments += 1
            let bytes = item.fileWrapper?.regularFileContents?.count ?? 0
            if item.image != nil || bytes > 0 { attachmentsWithBytes += 1 }
        }
        attributed.enumerateAttribute(.link, in: whole) { value, _, _ in
            if value != nil { links += 1 }
        }
        attributed.enumerateAttribute(.paragraphStyle, in: whole) { value, _, _ in
            guard let style = value as? NSParagraphStyle else { return }
            tableCells += style.textBlocks.filter { $0 is NSTextTableBlock }.count
        }
        return [
            "length": attributed.length,
            "attachments": attachments,
            "attachments_with_bytes": attachmentsWithBytes,
            "links": links,
            "table_cells": tableCells,
        ]
    }

    /// Everything currently on the pasteboard, so it can be handed back.
    ///
    /// Taking the pasteboard is a side effect on something the user owns, so it
    /// is borrowed and returned rather than clobbered.
    static func snapshot() -> [[String: Data]] {
        let board = NSPasteboard.general
        return (board.pasteboardItems ?? []).map { item in
            var saved: [String: Data] = [:]
            for type in item.types {
                if let data = item.data(forType: type) {
                    saved[type.rawValue] = data
                }
            }
            return saved
        }
    }

    static func restore(_ saved: [[String: Data]]) {
        let board = NSPasteboard.general
        board.clearContents()
        let items: [NSPasteboardItem] = saved.map { entry in
            let item = NSPasteboardItem()
            for (type, data) in entry {
                item.setData(data, forType: NSPasteboard.PasteboardType(type))
            }
            return item
        }
        if !items.isEmpty { board.writeObjects(items) }
    }

    /// Put rich text on the pasteboard in the flavours Notes prefers.
    static func write(_ attributed: NSAttributedString) throws {
        let whole = NSRange(location: 0, length: attributed.length)
        guard let rtfd = attributed.rtfd(
            from: whole,
            documentAttributes: [.documentType: NSAttributedString.DocumentType.rtfd]
        ) else {
            throw BridgeError("could not produce RTFD from the converted HTML")
        }
        let board = NSPasteboard.general
        board.clearContents()
        let item = NSPasteboardItem()
        item.setData(rtfd, forType: .rtfd)
        if let rtf = attributed.rtf(from: whole, documentAttributes: [:]) {
            item.setData(rtf, forType: .rtf)
        }
        item.setString(attributed.string, forType: .string)
        board.writeObjects([item])
    }
}
