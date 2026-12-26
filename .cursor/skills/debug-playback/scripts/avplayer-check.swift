// Plays a file or URL with Apple's AVPlayer on the Mac for up to 20 seconds (muted), and prints PLAYING with the
// duration or FAILED with CoreMedia's own error ("content range mismatch", unsupported codec...). Close to what
// Safari, AirPlay and the Apple TV app do with the same file or server.
//
//     swift avplayer-check.swift movie.mp4
//     swift avplayer-check.swift 'http://host:8080/media/<id>?k=<key>'
import AVFoundation

guard CommandLine.arguments.count > 1 else {
    print("usage: swift avplayer-check.swift <file-or-url>")
    exit(64)
}
let arg = CommandLine.arguments[1]
let url = arg.hasPrefix("http") ? URL(string: arg)! : URL(fileURLWithPath: arg)
let item = AVPlayerItem(url: url)
let player = AVPlayer(playerItem: item)
player.isMuted = true
player.play()

let deadline = Date().addingTimeInterval(20)
while Date() < deadline {
    RunLoop.main.run(until: Date().addingTimeInterval(0.5))
    if item.status == .failed {
        let error = item.error as NSError?
        print("FAILED:", error?.localizedDescription ?? "unknown")
        if let underlying = error?.userInfo[NSUnderlyingErrorKey] as? NSError {
            print("  underlying:", underlying.domain, underlying.code, underlying.localizedDescription)
        }
        exit(1)
    }
    if item.status == .readyToPlay && player.currentTime().seconds > 2 {
        print("PLAYING at \(player.currentTime().seconds)s of \(item.duration.seconds)s")
        exit(0)
    }
}
print("TIMEOUT: status \(item.status.rawValue), at \(player.currentTime().seconds)s")
exit(2)
