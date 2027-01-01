import AppKit
import Charts
import SwiftUI

struct Forecast: Decodable {
    let values: [Double]
    let startMinute: Int
    let ceiling: Double
    let stops: [Stop]

    struct Stop: Decodable {
        let location: Double
        let rgb: [Double]
    }
}

struct RainChart: View {
    let forecast: Forecast
    @Environment(\.colorScheme) private var scheme

    private var labelColor: Color {
        Color(white: scheme == .light ? 0.22 : 0.90)
    }

    private func gradient(fill: Bool) -> LinearGradient {
        let ink = scheme == .light && !fill ? 0.77 : 1.0
        let stops = forecast.stops.map { stop -> Gradient.Stop in
            let rgb = stop.rgb.map { $0 * ink / 255 }
            let color = Color(.sRGB, red: rgb[0], green: rgb[1], blue: rgb[2])
            let opacity = fill ? 0.12 + 0.55 * stop.location : 1
            return Gradient.Stop(color: color.opacity(opacity), location: stop.location)
        }
        return LinearGradient(stops: stops, startPoint: .bottom, endPoint: .top)
    }

    private func timeLabel(_ offset: Int) -> String {
        if offset == 0 { return "Now" }
        let clock = (forecast.startMinute + offset) % 1440
        return String(format: "%02d:%02d", clock / 60, clock % 60)
    }

    var body: some View {
        let values = forecast.values
        let count = values.count
        let ceiling = forecast.ceiling
        let fill = gradient(fill: true)
        let stroke = gradient(fill: false)
        let ticks = (0...4).map { Double($0 * count / 4) }
        Chart {
            ForEach(0...count, id: \.self) { i in
                // 最后一个值覆盖最后一分钟，横轴末端对应完整的预报时段。
                let value = values[min(i, count - 1)]
                AreaMark(x: .value("Minute", Double(i)), y: .value("Precipitation rate", value))
                    .foregroundStyle(fill).alignsMarkStylesWithPlotArea()
                LineMark(x: .value("Minute", Double(i)), y: .value("Precipitation rate", value))
                    .foregroundStyle(stroke).alignsMarkStylesWithPlotArea()
                    .lineStyle(StrokeStyle(lineWidth: 1.6, lineCap: .round, lineJoin: .round))
            }
        }
        .chartXScale(domain: 0...Double(count), range: .plotDimension(padding: 0))
        .chartYScale(domain: 0...ceiling, range: .plotDimension(padding: 0))
        .chartYAxis {
            AxisMarks(position: .trailing, values: [ceiling * 0.25, ceiling * 0.75]) { tick in
                AxisGridLine(stroke: StrokeStyle(lineWidth: 0.5, dash: [3, 3]))
                    .foregroundStyle(labelColor.opacity(0.35))
                if let value = tick.as(Double.self) {
                    AxisValueLabel {
                        Text(String(format: "%.1f", value))
                            .font(.system(size: 10, weight: .medium).monospacedDigit())
                            .foregroundStyle(labelColor)
                            .frame(width: 30, alignment: .trailing)
                    }
                }
            }
        }
        .chartXAxis {
            AxisMarks(preset: .aligned, values: ticks) { tick in
                let anchor: UnitPoint = tick.index == 0 ? .topLeading : (tick.index == 4 ? .topTrailing : .top)
                AxisValueLabel(anchor: anchor, collisionResolution: .disabled, horizontalSpacing: 0, verticalSpacing: 4) {
                    Text(timeLabel(Int(ticks[tick.index])))
                        .font(.system(size: 10, weight: .medium).monospacedDigit())
                        .foregroundStyle(labelColor)
                }
            }
        }
        .frame(width: 238, height: 70)
        .overlay(alignment: .bottomTrailing) {
            Text("mm/h").font(.system(size: 10, weight: .medium)).foregroundStyle(labelColor)
        }
        .padding(.horizontal, 1)
        .padding(.vertical, 3)
    }
}

@main
struct RenderRain {
    @MainActor static func png<V: View>(_ view: V) -> String {
        let renderer = ImageRenderer(content: view)
        renderer.scale = 2
        guard let image = renderer.cgImage else { exit(1) }
        let bitmap = NSBitmapImageRep(cgImage: image)
        bitmap.size = NSSize(width: image.width / 2, height: image.height / 2)
        guard let data = bitmap.representation(using: .png, properties: [:]) else { exit(1) }
        return data.base64EncodedString()
    }

    static func color(_ hex: String) -> Color {
        guard let rgb = UInt32(hex.dropFirst(), radix: 16) else { exit(1) }
        return Color(.sRGB, red: Double(rgb >> 16) / 255,
                     green: Double((rgb >> 8) & 255) / 255, blue: Double(rgb & 255) / 255)
    }

    // 只给主菜单的图标加左边距，保留图标与文字之间的原生间距。
    @MainActor static func menuIcons(_ palettes: [String: [String]]) -> [String: String] {
        var images: [String: String] = [:]
        for (symbol, colors) in palettes {
            guard let first = colors.first, NSImage(systemSymbolName: symbol, accessibilityDescription: nil) != nil
            else { continue }
            let icon = Image(systemName: symbol).font(.system(size: 13))
                .symbolRenderingMode(.palette)
                .foregroundStyle(color(first), color(colors.last ?? first))
                .frame(width: 20, height: 18)
                .padding(.leading, 26)
            images[symbol] = png(icon)
        }
        return images
    }

    // SwiftBar 将 sfimage 固定在文字左边，预报有雨时需把时间和双色图标一起绘制。
    @MainActor static func title(_ args: [String]) -> String {
        // 阴天没有降雨时间时，在原生图文间距上再加 2 pt。
        if args.count == 4, args[0].isEmpty, args[2] == "cloud.fill" {
            return png(Image(systemName: args[2]).font(.system(size: 14))
                .foregroundStyle(color(args[3]))
                .padding(.trailing, 2)
                .frame(height: 18))
        }
        guard args.count == 5, NSImage(systemSymbolName: args[2], accessibilityDescription: nil) != nil else { exit(1) }
        let view = HStack(spacing: 7) {
            Text(args[0]).font(.custom("Sarasa Mono SC", size: 13))
                .foregroundStyle(color(args[1])).frame(width: 34)
            Image(systemName: args[2]).font(.system(size: 13))
                .symbolRenderingMode(.palette)
                .foregroundStyle(color(args[3]), color(args[4]))
                .frame(width: 20)
                .offset(y: 0.5)
        }
        .padding(.trailing, 5)
        .frame(height: 18)
        return png(view)
    }

    @MainActor static func main() throws {
        if CommandLine.arguments.dropFirst().first == "--title" {
            print(title(Array(CommandLine.arguments.dropFirst(2))))
            return
        }
        let input = FileHandle.standardInput.readDataToEndOfFile()
        if CommandLine.arguments.dropFirst().first == "--menu-icons" {
            let palettes = try JSONDecoder().decode([String: [String]].self, from: input)
            FileHandle.standardOutput.write(try JSONEncoder().encode(menuIcons(palettes)))
            return
        }
        let forecast = try JSONDecoder().decode(Forecast.self, from: input)
        guard forecast.values.count >= 2, forecast.stops.allSatisfy({ $0.rgb.count == 3 }) else { exit(1) }
        var images: [String] = []
        for scheme in [ColorScheme.light, .dark] {
            let view = RainChart(forecast: forecast).environment(\.colorScheme, scheme)
            images.append(png(view))
        }
        print(images.joined(separator: ","))
    }
}
