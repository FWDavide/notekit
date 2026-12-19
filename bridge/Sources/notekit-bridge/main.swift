import AppKit
import Foundation

struct BridgeError: Error, CustomStringConvertible {
    let description: String
    init(_ message: String) { self.description = message }
}

func emit(_ payload: [String: Any]) -> Never {
    let data = try! JSONSerialization.data(
        withJSONObject: payload, options: [.prettyPrinted, .sortedKeys]
    )
    FileHandle.standardOutput.write(data)
    FileHandle.standardOutput.write("\n".data(using: .utf8)!)
    exit(payload["ok"] as? Bool == true ? 0 : 1)
}

func fail(_ message: String) -> Never {
    emit(["ok": false, "error": message])
}

func argument(_ name: String) -> String? {
    let args = CommandLine.arguments
    guard let i = args.firstIndex(of: "--\(name)"), i + 1 < args.count else { return nil }
    return args[i + 1]
}

let command = CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : ""

switch command {

case "convert":
    // Convert HTML and report what came out, without touching the pasteboard.
    guard let path = argument("html") else { fail("--html is required") }
    do {
        let html = try String(contentsOfFile: path, encoding: .utf8)
        let attributed = try Pasteboard.attributedString(fromHTML: html)
        var payload = Pasteboard.describe(attributed)
        payload["ok"] = true
        emit(payload)
    } catch { fail("\(error)") }

case "stale-markers":
    // For tests: the markers in one file's text that another's does not hold.
    guard let screenPath = argument("on-screen"), let expectPath = argument("expect-text") else {
        fail("--on-screen and --expect-text are required")
    }
    do {
        let onScreen = try String(contentsOfFile: screenPath, encoding: .utf8)
        let expected = try String(contentsOfFile: expectPath, encoding: .utf8)
        emit(["ok": true, "stale": Target.staleMarkers(onScreen: onScreen, expected: expected)])
    } catch { fail("\(error)") }

case "inspect-target":
    // What note is on screen right now, and does it match what we expect?
    do {
        let editor = try Target.editor()
        let onScreen = Target.settledText(of: editor)
        var payload: [String: Any] = [
            "ok": true,
            "on_screen_prefix": String(onScreen.prefix(160)),
            "on_screen_length": onScreen.count,
        ]
        if let path = argument("expect-text") {
            let expected = try String(contentsOfFile: path, encoding: .utf8)
            payload["matches"] = Target.matches(onScreen: onScreen, expected: expected)
        }
        if let path = argument("find") {
            // Which of these strings, one a line, are anywhere on screen.
            let wanted = try String(contentsOfFile: path, encoding: .utf8)
                .split(separator: "\n").map(String.init).filter { !$0.isEmpty }
            payload["found"] = wanted.filter { onScreen.contains($0) }
        }
        emit(payload)
    } catch { fail("\(error)") }

case "paste-into":
    // The dangerous sequence, with its safety check inside it rather than
    // beside it, so a caller cannot perform the paste while skipping the
    // verification.
    guard let htmlPath = argument("html") else { fail("--html is required") }
    guard let expectPath = argument("expect-text") else {
        fail("--expect-text is required; pasting without a target check is not offered")
    }
    do {
        let html = try String(contentsOfFile: htmlPath, encoding: .utf8)
        let expected = try String(contentsOfFile: expectPath, encoding: .utf8)
        let attributed = try Pasteboard.attributedString(fromHTML: html)
        let summary = Pasteboard.describe(attributed)

        try Target.bringToFront()
        var found: (window: AXUIElement, editor: AXUIElement, text: String)
        do {
            found = try Target.editor(holding: {
                Target.matches(onScreen: $0, expected: expected)
            })
            // The right note, but is it showing its last save? Wait for Notes
            // to merge it, then look again; refuse rather than paste over it.
            let deadline = Date().addingTimeInterval(20)
            while !Target.staleMarkers(onScreen: found.text, expected: expected).isEmpty {
                guard Date() < deadline else {
                    fail("Notes has not shown this note's last save yet: its editor still "
                         + "holds text the database no longer has. No keystrokes were sent.")
                }
                usleep(500_000)
                found = try Target.editor(holding: {
                    Target.matches(onScreen: $0, expected: expected)
                })
            }
        } catch {
            let onScreen = (try? Target.settledText(of: Target.editor())) ?? ""
            fail(
                "the note on screen is not the note being written. Expected "
                + "text starting \(String(expected.prefix(60)).debugDescription), "
                + "found \(String(onScreen.prefix(60)).debugDescription). "
                + "No keystrokes were sent."
            )
        }
        let editor = found.editor

        // Its window to the front, then focus on this very editor, proved by
        // identity: a role check alone passes for the editor of any other note
        // window, and the keys would go to that note.
        Target.raise(found.window)
        try Target.bringToFront()
        try Typing.focusExactly(editor)
        guard Typing.notesIsFrontmost() else {
            fail("Notes is not the frontmost app; \(Target.frontmostName()) is. "
                 + "No keystrokes were sent.")
        }

        let saved = Pasteboard.snapshot()
        try Pasteboard.write(attributed)
        try Target.selectAllAndPaste()
        usleep(600_000)
        Pasteboard.restore(saved)

        var payload = summary
        payload["ok"] = true
        payload["pasted"] = true
        payload["pasteboard_restored"] = true
        emit(payload)
    } catch { fail("\(error)") }

case "editor-state":
    // Read only: what the editor holds, where the selection is, what has focus.
    do {
        let editor: AXUIElement
        let value: String
        if let holding = argument("holding") {
            // Only in front does Notes list every window; behind another app
            // AXWindows came back empty and only the main window was visible.
            try Target.bringToFront()
            let found = try Target.editor(holding: { $0.contains(holding) })
            (editor, value) = (found.editor, found.text)
        } else {
            editor = try Target.editor()
            value = Target.settledText(of: editor)
        }
        var payload: [String: Any] = [
            "ok": true,
            "text": value,
            "length_utf16": (value as NSString).length,
            "frontmost": Typing.notesIsFrontmost(),
            "windows": try Typing.windows(),
        ]
        if let r = Typing.selectedRange(editor) {
            payload["selection"] = [r.location, r.length]
        }
        if let focused = try Typing.focusedElement() {
            payload["focused_role"] = Typing.role(focused)
            payload["focused_is_editor"] = CFEqual(focused, editor)
        }
        emit(payload)
    } catch { fail("\(error)") }

case "type-at":
    // Select a unique target in the note on screen, prove the selection, then
    // type. The proofs live inside the command, as they do for paste-into, so
    // no caller can type while skipping them.
    guard let target = argument("select") else { fail("--select is required") }
    guard let text = argument("text") else { fail("--text is required") }
    let terminator = argument("terminator") ?? "space"
    let method = argument("method") ?? "keystroke"
    let after = (argument("after") ?? "").split(separator: ",").map(String.init)
    // Whether any key has gone out. A caller may retry a failure only when none
    // has, so every failure says which side of the first key it happened on.
    var sent = false
    do {
        try Target.bringToFront()
        let found = try Target.editor(holding: {
            (try? Typing.uniqueRange(of: target, in: $0)) != nil
        })
        let editor = found.editor
        let before = found.text
        let range = try Typing.uniqueRange(of: target, in: before)

        Target.raise(found.window)
        try Target.bringToFront()
        try Typing.focusExactly(editor)
        try Typing.select(editor, range: range, expected: target)
        guard Typing.notesIsFrontmost() else {
            fail("Notes is not the frontmost app; \(Target.frontmostName()) is. "
                 + "No keystrokes were sent.")
        }
        // Focus again, last thing before the first key, in case anything
        // moved it while the selection was being proved.
        guard let focused = try Typing.focusedElement(), CFEqual(focused, editor) else {
            fail("focus left the note editor before typing. No keystrokes were sent.")
        }

        guard ["keystroke", "unicode"].contains(method) else {
            fail("unknown method \(method.debugDescription)")
        }
        sent = true
        switch method {
        case _ where text.isEmpty: break
        case "keystroke": try Typing.typeKeystroke(text)
        default: try Typing.typeUnicode(text)
        }
        usleep(350_000)
        let windowsAfterText = try Typing.windows()
        let focusAfterText = try Typing.focusedElement().map { Typing.role($0) } ?? ""
        let selectionAfterText = Typing.selectedRange(editor).map { [$0.location, $0.length] }

        if terminator != "none" { try Typing.press(terminator) }
        for key in after where !key.isEmpty {
            usleep(250_000)
            try Typing.press(key)
        }
        usleep(500_000)

        let value = Target.settledText(of: editor)
        var payload: [String: Any] = [
            "ok": true,
            "typed": true,
            "selected": [range.location, range.length],
            "context_before": Typing.context(before, around: range),
            "context_after": Typing.context(
                value, around: NSRange(location: range.location, length: 0), width: 30
            ),
            "target_still_present": (value as NSString).range(of: target).location != NSNotFound,
            "windows_after_text": windowsAfterText,
            "focus_after_text": focusAfterText,
            "length_before": (before as NSString).length,
            "length_after": (value as NSString).length,
        ]
        if let s = selectionAfterText { payload["selection_after_text"] = s }
        if let r = Typing.selectedRange(editor) { payload["selection_after"] = [r.location, r.length] }
        emit(payload)
    } catch {
        emit(["ok": false, "error": "\(error)", "keystrokes_sent": sent])
    }

default:
    fail("unknown command \(command.debugDescription). "
         + "Use convert, inspect-target, paste-into, editor-state or type-at.")
}
