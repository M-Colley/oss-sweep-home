// Render the OSS Sweep fork and spark at each required Finder and Dock resolution.
import AppKit

let directory = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
let green = NSColor(srgbRed: 0.06, green: 0.35, blue: 0.26, alpha: 1)
let paper = NSColor(srgbRed: 0.96, green: 0.99, blue: 0.93, alpha: 1)
let orange = NSColor(srgbRed: 0.96, green: 0.35, blue: 0.14, alpha: 1)

func paint(_ points: Int, _ scale: Int) throws {
    let pixels = points * scale
    let image = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: pixels, pixelsHigh: pixels,
        bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
        colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
    let context = NSGraphicsContext(bitmapImageRep: image)!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = context
    let unit = CGFloat(pixels) / 100
    context.cgContext.scaleBy(x: unit, y: unit)
    paper.setFill()
    NSBezierPath(roundedRect: NSRect(x: 8, y: 8, width: 84, height: 84), xRadius: 19, yRadius: 19).fill()
    green.setStroke()
    let fork = NSBezierPath()
    fork.lineWidth = 7
    fork.lineCapStyle = .round
    fork.move(to: NSPoint(x: 35, y: 31))
    fork.line(to: NSPoint(x: 35, y: 69))
    fork.move(to: NSPoint(x: 35, y: 45))
    fork.curve(to: NSPoint(x: 66, y: 56), controlPoint1: NSPoint(x: 57, y: 43),
               controlPoint2: NSPoint(x: 63, y: 47))
    fork.stroke()
    for y in [22, 61] {
        let ring = NSBezierPath(ovalIn: NSRect(x: 27, y: CGFloat(y), width: 16, height: 16))
        ring.lineWidth = 6
        ring.fill()
        ring.stroke()
    }
    orange.setFill()
    let spark = NSBezierPath()
    spark.move(to: NSPoint(x: 66, y: 85))
    for (x,y) in [(84,68),(66,51),(48,68),(66,85)] {
        let center = NSPoint(x: 66, y: 68)
        spark.curve(to: NSPoint(x: CGFloat(x),y: CGFloat(y)), controlPoint1: center, controlPoint2: center)
    }
    spark.fill()
    NSGraphicsContext.restoreGraphicsState()
    let suffix = scale == 1 ? "" : "@2x"
    let path = directory.appendingPathComponent("icon_\(points)x\(points)\(suffix).png")
    try image.representation(using: .png, properties: [:])!.write(to: path)
}

for points in [16, 32, 128, 256, 512] {
    try paint(points, 1)
    try paint(points, 2)
}
