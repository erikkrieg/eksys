// One process per request. Only the Secure Enclave's device-bound, wrapped
// representation is persisted. The signing operation itself requests Touch ID.
import CryptoKit
import Darwin
import Foundation
import LocalAuthentication
import Security

private let keyName = "deploy-key.sealed"

private struct Failure: Error {
    let message: String
    init(_ message: String) { self.message = message }
}

private func openState(_ path: String) throws -> Int32 {
    guard getuid() == geteuid(), geteuid() != 0, path.hasPrefix("/"),
          !path.hasSuffix("/"), !path.hasSuffix("/."), !path.hasSuffix("/..") else {
        throw Failure("Run as the Mac user with an absolute state directory.")
    }
    let fd = open(path, O_RDONLY | O_DIRECTORY | O_CLOEXEC | O_NOFOLLOW)
    var info = stat()
    guard fd >= 0, fstat(fd, &info) == 0, info.st_uid == geteuid(),
          info.st_mode & 0o7777 == 0o700 else {
        if fd >= 0 { close(fd) }
        throw Failure("Touch ID requires a private state directory owned by you (0700).")
    }
    return fd
}

@available(macOS 11, *)
private func loadKey(_ directory: Int32) throws -> Data? {
    let fd = openat(directory, keyName, O_RDONLY | O_NONBLOCK | O_CLOEXEC | O_NOFOLLOW)
    if fd < 0 && errno == ENOENT { return nil }
    guard fd >= 0 else { throw Failure("Cannot open the saved Touch ID key.") }
    defer { close(fd) }
    var info = stat()
    guard fstat(fd, &info) == 0, info.st_uid == geteuid(), info.st_nlink == 1,
          info.st_mode == (S_IFREG | 0o600), (1...16384).contains(info.st_size) else {
        throw Failure("The saved Touch ID key must be a private regular file owned by you (0600).")
    }
    let file = FileHandle(fileDescriptor: fd, closeOnDealloc: false)
    guard let bytes = try file.read(upToCount: Int(info.st_size) + 1),
          bytes.count == info.st_size else {
        throw Failure("Cannot read the saved Touch ID key.")
    }
    return bytes
}

@available(macOS 11, *)
private func saveKey(_ bytes: Data, in directory: Int32) throws {
    let temporary = ".deploy-key-" + UUID().uuidString
    let fd = openat(directory, temporary, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC | O_NOFOLLOW, 0o600)
    guard fd >= 0 else { throw Failure("Cannot create the wrapped Touch ID key file.") }
    defer {
        close(fd)
        unlinkat(directory, temporary, 0)
    }
    guard fchmod(fd, 0o600) == 0 else { throw Failure("Cannot set private Touch ID key permissions.") }
    let file = FileHandle(fileDescriptor: fd, closeOnDealloc: false)
    try file.write(contentsOf: bytes)
    try file.synchronize()
    // Publish a complete file without ever replacing another enrollment.
    guard linkat(directory, temporary, directory, keyName, 0) == 0 else {
        throw Failure("Could not save the Touch ID key without overwriting an existing file.")
    }
}

@available(macOS 11, *)
private func request() throws -> (bytes: Data, reason: String) {
    var bytes = Data()
    let limit = 8192
    while let part = try FileHandle.standardInput.read(upToCount: limit + 1 - bytes.count),
          !part.isEmpty {
        bytes.append(part)
        guard bytes.count <= limit else { throw Failure("Deployment request too large.") }
    }
    // Verify that the displayed host and revision are unambiguous. Reject
    // duplicate keys and noncanonical JSON, and sign only the original bytes.
    guard bytes.allSatisfy({ $0 < 128 }),
          let fields = try JSONSerialization.jsonObject(with: bytes) as? [String: Any],
          fields["purpose"] as? String == "eksys-deploy-v1",
          let host = fields["host"] as? String, host != "eksys",
          host.range(of: #"\A[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?\z"#, options: .regularExpression) != nil,
          let revision = fields["revision"] as? String,
          revision.range(of: #"\A(?:[a-f0-9]{40}|[a-f0-9]{64})\z"#, options: .regularExpression) != nil,
          try JSONSerialization.data(withJSONObject: fields, options: [.sortedKeys, .withoutEscapingSlashes]) == bytes else {
        throw Failure("Invalid deployment request.")
    }
    return (bytes, "Deploy \(host) at \(revision.prefix(12))")
}

@available(macOS 11, *)
private func run() throws -> Data {
    let args = CommandLine.arguments
    guard args.count == 3, ["init", "public", "sign"].contains(args[1]) else {
        throw Failure("Usage: fleet-touchid init|public|sign <state-dir>")
    }
    let directory = try openState(args[2])
    defer { close(directory) }
    let approval = args[1] == "sign" ? try request() : nil
    let sealed = try loadKey(directory)
    guard sealed != nil || args[1] == "init" else {
        throw Failure("This Mac has no saved Touch ID key. Enrollment is required.")
    }
    guard SecureEnclave.isAvailable else { throw Failure("This Mac requires a Secure Enclave.") }
    let context = LAContext()
    defer { context.invalidate() }
    if approval != nil || sealed == nil {
        guard context.canEvaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, error: nil),
              context.biometryType == .touchID else {
            throw Failure("Touch ID is unavailable. Check your fingerprints and unlock your Mac.")
        }
    }
    context.interactionNotAllowed = approval == nil
    context.localizedFallbackTitle = ""
    context.touchIDAuthenticationAllowableReuseDuration = 0
    if let approval = approval { context.localizedReason = approval.reason }

    typealias SigningKey = SecureEnclave.P256.Signing.PrivateKey
    let key: SigningKey
    if let sealed = sealed {
        do {
            key = try SigningKey(dataRepresentation: sealed, authenticationContext: context)
        } catch {
            throw Failure("Cannot open this Mac’s saved Touch ID key. Check enrollment.")
        }
    } else {
        guard let policy = SecAccessControlCreateWithFlags(nil, kSecAttrAccessibleWhenUnlockedThisDeviceOnly,
                                                         [.privateKeyUsage, .biometryCurrentSet], nil) else {
            throw Failure("Cannot require Touch ID for the deployment key.")
        }
        key = try SigningKey(accessControl: policy, authenticationContext: context)
        try saveKey(key.dataRepresentation, in: directory)
    }
    if let approval = approval {
        do {
            return try key.signature(for: approval.bytes).derRepresentation
        } catch {
            throw Failure("Touch ID approval was cancelled or failed. Nothing was signed.")
        }
    }
    return key.publicKey.derRepresentation
}

do {
    guard #available(macOS 11, *) else { throw Failure("Touch ID deployments require macOS 11 or newer.") }
    print(try run().base64EncodedString())
} catch {
    let message = (error as? Failure)?.message ?? "Cannot complete this Mac’s Touch ID key operation."
    FileHandle.standardError.write(Data((message + "\n").utf8))
    exit(1)
}
