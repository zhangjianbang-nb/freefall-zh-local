import Foundation

/// Looks up a UI string in the app's `Localizable.strings`, falling back to the
/// English key when no localization exists (the tests and CLI tools run without
/// an app bundle). Static SwiftUI literals are localized by SwiftUI itself;
/// this helper is for computed strings and formatted messages.
public func FF(_ key: String) -> String {
    NSLocalizedString(key, tableName: nil, bundle: .main, value: key, comment: "")
}

/// Localizes a format string, then fills in its arguments. Keys use the same
/// printf placeholders as the English text (`%@`, `%lld`, `%d`, `%.1f`, ...).
public func FF(_ key: String, _ args: CVarArg...) -> String {
    let format = NSLocalizedString(key, tableName: nil, bundle: .main, value: key, comment: "")
    // No locale here: %lld is a literal integer (port numbers must not gain
    // grouping separators such as "8,765" under some locales).
    return String(format: format, arguments: args)
}
