// Vendored from github.com/apple/ml-stable-diffusion (ea2805dc, LICENSE.md). Marked `nonisolated` because
// this app's module defaults to the main actor; the pipeline must run off the main thread.
import CoreML

@available(iOS 16.2, macOS 13.1, *)
nonisolated public protocol RandomSource {
    mutating func nextNormal(mean: Double, stdev: Double) -> Double
    
    mutating func normalShapedArray(_ shape: [Int], mean: Double, stdev: Double) -> MLShapedArray<Double>
}
