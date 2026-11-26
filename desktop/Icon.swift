import CoreGraphics
import Foundation
import ImageIO
import UniformTypeIdentifiers

let size = 1024
let colorSpace = CGColorSpace(name: CGColorSpace.sRGB)!
let canvas = CGContext(
    data: nil, width: size, height: size, bitsPerComponent: 8, bytesPerRow: 0,
    space: colorSpace, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
)!

func color(_ hex: UInt32, alpha: CGFloat = 1) -> CGColor {
    CGColor(
        srgbRed: CGFloat((hex >> 16) & 255) / 255,
        green: CGFloat((hex >> 8) & 255) / 255,
        blue: CGFloat(hex & 255) / 255,
        alpha: alpha
    )
}

func rounded(_ rect: CGRect, _ radius: CGFloat) -> CGPath {
    CGPath(roundedRect: rect, cornerWidth: radius, cornerHeight: radius, transform: nil)
}

func fill(_ path: CGPath, _ color: CGColor) {
    canvas.addPath(path)
    canvas.setFillColor(color)
    canvas.fillPath()
}

let shape = rounded(CGRect(x: 100, y: 100, width: 824, height: 824), 190)
canvas.setShadow(offset: CGSize(width: 0, height: -14), blur: 30, color: color(0x0b110b, alpha: 0.48))
fill(shape, color(0x232b20))
canvas.setShadow(offset: .zero, blur: 0, color: nil)

canvas.saveGState()
canvas.addPath(shape)
canvas.clip()
let background = CGGradient(
    colorsSpace: colorSpace, colors: [color(0x39482d), color(0x1d251d)] as CFArray, locations: [0, 1]
)!
canvas.drawLinearGradient(background, start: CGPoint(x: 240, y: 880), end: CGPoint(x: 790, y: 120), options: [])
canvas.restoreGState()

canvas.addPath(rounded(CGRect(x: 105, y: 105, width: 814, height: 814), 185))
canvas.setLineWidth(9)
canvas.setStrokeColor(color(0x627451))
canvas.strokePath()

fill(rounded(CGRect(x: 247, y: 324, width: 275, height: 376), 42), color(0xd4f387))
fill(rounded(CGRect(x: 559, y: 490, width: 216, height: 210), 37), color(0xa8c26c))
fill(rounded(CGRect(x: 559, y: 324, width: 216, height: 129), 32), color(0x768f52))

let file = URL(fileURLWithPath: CommandLine.arguments[1])
let output = CGImageDestinationCreateWithURL(file as CFURL, UTType.png.identifier as CFString, 1, nil)!
CGImageDestinationAddImage(output, canvas.makeImage()!, nil)
precondition(CGImageDestinationFinalize(output))
