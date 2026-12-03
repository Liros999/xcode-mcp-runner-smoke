import Foundation
import Vision

let image = URL(fileURLWithPath: CommandLine.arguments[1])
let request = VNRecognizeTextRequest()
try VNImageRequestHandler(url: image).perform([request])
let text = (request.results ?? []).compactMap { $0.topCandidates(1).first?.string }.joined(separator: " ")
print("Simulator screen text: \(text)")
guard text.uppercased().contains("WATCH OK") else {
    FileHandle.standardError.write(Data("Expected WATCH OK on the simulator screen\n".utf8))
    exit(1)
}
