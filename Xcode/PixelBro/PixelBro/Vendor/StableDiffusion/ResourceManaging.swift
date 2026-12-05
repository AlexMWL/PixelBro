// Vendored from github.com/apple/ml-stable-diffusion (ea2805dc, LICENSE.md). Marked `nonisolated` because
// this app's module defaults to the main actor; the pipeline must run off the main thread.
// For licensing see accompanying LICENSE.md file.
// Copyright (C) 2022 Apple Inc. All Rights Reserved.

/// Protocol for managing internal resources
nonisolated public protocol ResourceManaging {

    /// Request resources to be loaded and ready if possible
    func loadResources() throws

    /// Request resources are unloaded / remove from memory if possible
    func unloadResources()
}

nonisolated extension ResourceManaging {
    /// Request resources are pre-warmed by loading and unloading
    func prewarmResources() throws {
        try loadResources()
        unloadResources()
    }
}
