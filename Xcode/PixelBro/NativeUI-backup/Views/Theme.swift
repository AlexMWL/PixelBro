import AVKit
import SwiftUI

/// Markdown text (bold, italics, links, code) as PixelBro writes it.
struct RichText: View {
    let text: String
    var body: some View {
        if let attr = try? AttributedString(markdown: text, options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace)) {
            Text(attr).textSelection(.enabled)
        } else {
            Text(text).textSelection(.enabled)
        }
    }
}

/// An image the Mac serves (signed in: it's downloaded through the API client, then cached on the phone).
struct RemoteImage: View {
    @Environment(AppModel.self) private var app
    let path: String
    var contentMode: ContentMode = .fill
    @State private var image: UIImage?
    @State private var failed = false

    var body: some View {
        ZStack {
            if let image {
                Image(uiImage: image).resizable().aspectRatio(contentMode: contentMode)
            } else if failed {
                Image(systemName: "photo").font(.title2).foregroundStyle(.secondary)
            } else {
                ProgressView()
            }
        }
        .task(id: path) {
            do {
                let url = try await app.api.cachedFile(path)
                image = UIImage(contentsOfFile: url.path())
                failed = image == nil
            } catch {
                failed = true
            }
        }
    }
}

/// Plays a song or audio file from the Mac (downloaded first, so it works with the signed-in session).
struct AudioPlayerView: View {
    @Environment(AppModel.self) private var app
    let path: String
    var title: String?
    @State private var player: AVPlayer?
    @State private var playing = false
    @State private var loading = false
    @State private var progress: Double = 0
    @State private var duration: Double = 0

    var body: some View {
        HStack(spacing: 12) {
            Button {
                Task { await toggle() }
            } label: {
                Image(systemName: playing ? "pause.circle.fill" : "play.circle.fill")
                    .font(.system(size: 38))
                    .foregroundStyle(Theme.brand)
                    .overlay { if loading { ProgressView() } }
            }
            .buttonStyle(.plain)
            .accessibilityLabel(playing ? "Pause" : "Play")
            VStack(alignment: .leading, spacing: 4) {
                Text(title ?? "Song").font(.subheadline.weight(.semibold)).lineLimit(1)
                ProgressView(value: duration > 0 ? progress / duration : 0).tint(Theme.brand)
                Text(duration > 0 ? "\(fmt(progress)) / \(fmt(duration))" : " ")
                    .font(.caption2.monospacedDigit()).foregroundStyle(.secondary)
            }
        }
        .padding(10)
        .glassEffect(.regular, in: .rect(cornerRadius: 18))
        .onDisappear { player?.pause(); playing = false }
    }

    private func fmt(_ s: Double) -> String { String(format: "%d:%02d", Int(s) / 60, Int(s) % 60) }

    private func toggle() async {
        if let player {
            if playing { player.pause() } else { player.play() }
            playing.toggle()
            return
        }
        loading = true
        defer { loading = false }
        guard let url = try? await app.api.cachedFile(path) else { return }
        try? AVAudioSession.sharedInstance().setCategory(.playback)
        let p = AVPlayer(url: url)
        p.addPeriodicTimeObserver(forInterval: CMTime(seconds: 0.5, preferredTimescale: 600), queue: .main) { t in
            Task { @MainActor in
                progress = t.seconds
                if let d = p.currentItem?.duration.seconds, d.isFinite { duration = d }
                if let item = p.currentItem, item.duration.isValid, t >= item.duration { playing = false }
            }
        }
        player = p
        p.play()
        playing = true
    }
}

/// Plays a video from the Mac.
struct RemoteVideo: View {
    @Environment(AppModel.self) private var app
    let path: String
    @State private var player: AVPlayer?

    var body: some View {
        ZStack {
            if let player {
                VideoPlayer(player: player)
            } else {
                Rectangle().fill(.black.opacity(0.85)).overlay(ProgressView().tint(.white))
            }
        }
        .aspectRatio(16 / 9, contentMode: .fit)
        .clipShape(RoundedRectangle(cornerRadius: 14))
        .task(id: path) {
            if let url = try? await app.api.cachedFile(path) { player = AVPlayer(url: url) }
        }
        .onDisappear { player?.pause() }
    }
}

extension Double {
    var relativeDate: String {
        let d = Date(timeIntervalSince1970: self)
        return d.formatted(.relative(presentation: .named))
    }
}
