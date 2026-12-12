// Never pass key bytes on the command line. The first 32 bytes of stdin
// are the key, followed by either cleartext or nonce + ciphertext + tag.
import Foundation
import CryptoKit

let input = FileHandle.standardInput.readDataToEndOfFile()
guard input.count > 32, CommandLine.arguments.count == 2 else { exit(2) }
let key = SymmetricKey(data: input.prefix(32))
let body = input.dropFirst(32)
do {
    let output: Data
    switch CommandLine.arguments[1] {
    case "seal":
        guard let data = try AES.GCM.seal(body, using: key).combined else { exit(3) }
        output = data
    case "open":
        let box = try AES.GCM.SealedBox(combined: body)
        output = try AES.GCM.open(box, using: key)
    default: exit(2)
    }
    FileHandle.standardOutput.write(output)
} catch { exit(4) }
