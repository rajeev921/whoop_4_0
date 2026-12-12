// Local filter. Only the installer link on stdin, only PNG bytes on stdout.
import Foundation
import CoreImage
import CoreImage.CIFilterBuiltins

let payload = FileHandle.standardInput.readDataToEndOfFile()
let qr = CIFilter.qrCodeGenerator()
qr.message = payload
qr.correctionLevel = "M"

let context = CIContext(options: [.useSoftwareRenderer: true])
guard let image = qr.outputImage else { exit(1) }
let scaled = image.samplingNearest().transformed(by: CGAffineTransform(scaleX: 10, y: 10))
guard let bytes = context.pngRepresentation(
    of: scaled, format: .RGBA8, colorSpace: CGColorSpaceCreateDeviceRGB()
) else { exit(1) }
FileHandle.standardOutput.write(bytes)
