// Reads text in images with macOS Vision (Korean + English). Usage: ocr <image>...
// Prints one JSON line per image: {"file": ..., "lines": [{"text", "conf", "box": [x, y, w, h]}]} (box: 0..1, origin bottom-left)
import Foundation
import Vision

for path in CommandLine.arguments.dropFirst() {
    var lines: [[String: Any]] = []
    let url = URL(fileURLWithPath: path)
    let request = VNRecognizeTextRequest { req, _ in
        for obs in (req.results as? [VNRecognizedTextObservation]) ?? [] {
            guard let top = obs.topCandidates(1).first else { continue }
            let b = obs.boundingBox
            lines.append(["text": top.string, "conf": top.confidence,
                          "box": [b.origin.x, b.origin.y, b.size.width, b.size.height]])
        }
    }
    request.recognitionLevel = .accurate
    request.recognitionLanguages = ["ko-KR", "en-US"]
    request.usesLanguageCorrection = false
    let handler = VNImageRequestHandler(url: url, options: [:])
    try? handler.perform([request])
    let data = try! JSONSerialization.data(withJSONObject: ["file": path, "lines": lines])
    print(String(data: data, encoding: .utf8)!)
}
