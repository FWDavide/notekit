import AppKit
import ApplicationServices
import Foundation

/// Typing into a note at a proved position, which is the only way to make a tag.
///
/// A tag is created by typing `#name` and a terminator, never by pasting,
/// so restoring one means sending keystrokes. Every keystroke
/// here is preceded by three proofs, and if any of them fails nothing is typed:
///
///   1. the editor on screen contains the selection target exactly once. The
///      target is a random marker the caller pasted into this note, so finding
///      it proves both the note and the place;
///   2. focus is on that editor element, not merely on some text area. Focus in
///      the note list sends an arrow key, and the typing after it, into another
///      note;
///   3. the selection reads back as exactly the target, by range and by text.
///
/// Positions are NSString ranges, UTF-16 code units, which is what the note text
/// offsets in the database are too.
enum Typing {

    private static func attribute(_ element: AXUIElement, _ name: String) -> CFTypeRef? {
        var value: CFTypeRef?
        let err = AXUIElementCopyAttributeValue(element, name as CFString, &value)
        return err == .success ? value : nil
    }

    static func role(_ element: AXUIElement) -> String {
        (attribute(element, kAXRoleAttribute as String) as? String) ?? ""
    }

    static func selectedRange(_ element: AXUIElement) -> CFRange? {
        guard let raw = attribute(element, kAXSelectedTextRangeAttribute as String) else {
            return nil
        }
        let value = raw as! AXValue
        var range = CFRange(location: 0, length: 0)
        guard AXValueGetValue(value, .cfRange, &range) else { return nil }
        return range
    }

    static func selectedText(_ element: AXUIElement) -> String? {
        attribute(element, kAXSelectedTextAttribute as String) as? String
    }

    static func focusedElement() throws -> AXUIElement? {
        let app = try Target.notesApp()
        let root = AXUIElementCreateApplication(app.processIdentifier)
        guard let focused = attribute(root, kAXFocusedUIElementAttribute as String) else {
            return nil
        }
        return (focused as! AXUIElement)
    }

    /// Focus this editor and prove that focus is on this element, not just on
    /// some text area.
    static func focusExactly(_ editor: AXUIElement) throws {
        try Target.focus(editor)
        guard let focused = try focusedElement(), CFEqual(focused, editor) else {
            throw BridgeError(
                "focus is not on the note editor that holds the target. "
                + "No keystrokes were sent."
            )
        }
    }

    static func notesIsFrontmost() -> Bool {
        Target.notesHasFocus()
    }

    /// The unique range of `target` in `value`, or an error naming the count.
    static func uniqueRange(of target: String, in value: String) throws -> NSRange {
        let ns = value as NSString
        var found: [NSRange] = []
        var search = NSRange(location: 0, length: ns.length)
        while search.length > 0 {
            let r = ns.range(of: target, options: [.literal], range: search)
            if r.location == NSNotFound { break }
            found.append(r)
            let next = r.location + max(r.length, 1)
            search = NSRange(location: next, length: ns.length - next)
        }
        guard found.count == 1 else {
            throw BridgeError(
                "the target \(target.debugDescription) occurs \(found.count) time(s) "
                + "in the note on screen, not once. No keystrokes were sent."
            )
        }
        return found[0]
    }

    /// Select `range` and prove the selection is exactly `expected`.
    static func select(_ editor: AXUIElement, range: NSRange, expected: String) throws {
        var cf = CFRange(location: range.location, length: range.length)
        guard let value = AXValueCreate(.cfRange, &cf) else {
            throw BridgeError("could not build the selection range")
        }
        let err = AXUIElementSetAttributeValue(
            editor, kAXSelectedTextRangeAttribute as CFString, value
        )
        guard err == .success else {
            throw BridgeError("could not set the selection, AX error \(err.rawValue)")
        }
        usleep(150_000)
        guard let back = selectedRange(editor),
              back.location == range.location, back.length == range.length
        else {
            throw BridgeError(
                "the selection did not read back as \(range.location)+\(range.length). "
                + "No keystrokes were sent."
            )
        }
        guard selectedText(editor) == expected else {
            throw BridgeError(
                "the selected text is \(String(describing: selectedText(editor)).debugDescription), "
                + "not the target. No keystrokes were sent."
            )
        }
    }

    // ---- keystrokes ------------------------------------------------------

    static func runSystemEvents(_ body: String) throws {
        // System Events delivers to the frontmost app, whichever it is, so the
        // script refuses unless that is Notes at the moment the key goes out.
        let source = """
        tell application "System Events"
            tell process "Notes"
                if frontmost is false then error "Notes is not frontmost, no key sent"
                \(body)
            end tell
        end tell
        """
        var errorInfo: NSDictionary?
        guard let script = NSAppleScript(source: source) else {
            throw BridgeError("could not build the keystroke script")
        }
        script.executeAndReturnError(&errorInfo)
        if let errorInfo {
            throw BridgeError("keystrokes failed: \(errorInfo)")
        }
    }

    static func appleScriptString(_ value: String) -> String {
        "\"" + value
            .replacingOccurrences(of: "\\", with: "\\\\")
            .replacingOccurrences(of: "\"", with: "\\\"") + "\""
    }

    /// Type text through System Events, which maps each character onto the
    /// current keyboard layout.
    static func typeKeystroke(_ text: String) throws {
        try runSystemEvents("keystroke \(appleScriptString(text))")
    }

    /// Type text as Unicode key events, independent of the keyboard layout.
    /// No modifiers are involved, which is where CGEvent failed before.
    static func typeUnicode(_ text: String) throws {
        let app = try Target.notesApp()
        let source = CGEventSource(stateID: .hidSystemState)
        for character in text {
            let units = Array(String(character).utf16)
            for down in [true, false] {
                guard let event = CGEvent(
                    keyboardEventSource: source, virtualKey: 0, keyDown: down
                ) else {
                    throw BridgeError("could not create a key event")
                }
                event.flags = []
                units.withUnsafeBufferPointer { buffer in
                    event.keyboardSetUnicodeString(
                        stringLength: buffer.count, unicodeString: buffer.baseAddress
                    )
                }
                event.postToPid(app.processIdentifier)
                usleep(12_000)
            }
            usleep(25_000)
        }
    }

    static let keyCodes: [String: Int] = [
        "space": 49, "return": 36, "tab": 48, "escape": 53,
        "right": 124, "left": 123, "backspace": 51, "forwarddelete": 117,
    ]

    static let modifierNames: [String: String] = [
        "cmd": "command down", "shift": "shift down",
        "option": "option down", "ctrl": "control down",
    ]

    /// Press a named key, or a chord such as `shift+cmd+h`.
    static func press(_ name: String) throws {
        let parts = name.split(separator: "+").map(String.init)
        if parts.count > 1 {
            let mods = try parts.dropLast().map { part -> String in
                guard let m = modifierNames[part] else {
                    throw BridgeError("unknown modifier \(part.debugDescription)")
                }
                return m
            }
            let key = parts.last!
            guard key.count == 1 else { throw BridgeError("a chord takes one character") }
            try runSystemEvents(
                "keystroke \(appleScriptString(key)) using {\(mods.joined(separator: ", "))}"
            )
            return
        }
        guard let code = keyCodes[name] else {
            throw BridgeError("unknown key \(name.debugDescription)")
        }
        try postKey(CGKeyCode(code))
    }

    /// A plain key, with no modifier, posted to Notes' process alone.
    ///
    /// Posting to the process rather than through System Events means the key
    /// cannot reach any other app, whatever is frontmost. A Return that reaches
    /// a terminal can submit whatever is typed there. Modifiers are where
    /// CGEvent failed before, and these keys carry none.
    static func postKey(_ code: CGKeyCode) throws {
        let app = try Target.notesApp()
        let source = CGEventSource(stateID: .hidSystemState)
        for down in [true, false] {
            guard let event = CGEvent(
                keyboardEventSource: source, virtualKey: code, keyDown: down
            ) else {
                throw BridgeError("could not create a key event")
            }
            event.flags = []
            event.postToPid(app.processIdentifier)
            usleep(15_000)
        }
    }

    // ---- reporting -------------------------------------------------------

    /// Notes' windows, so a popup that appears while typing can be seen.
    static func windows() throws -> [[String: Any]] {
        let app = try Target.notesApp()
        let root = AXUIElementCreateApplication(app.processIdentifier)
        let list = (attribute(root, kAXWindowsAttribute as String) as? [AXUIElement]) ?? []
        return list.map { w in
            [
                "role": role(w),
                "subrole": (attribute(w, kAXSubroleAttribute as String) as? String) ?? "",
                "title": (attribute(w, kAXTitleAttribute as String) as? String) ?? "",
            ]
        }
    }

    static func context(_ value: String, around range: NSRange, width: Int = 24) -> String {
        let ns = value as NSString
        let start = max(0, range.location - width)
        let end = min(ns.length, range.location + range.length + width)
        return ns.substring(with: NSRange(location: start, length: end - start))
    }
}
