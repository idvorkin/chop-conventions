// Call Ear: records a Claude Code voice call as two aligned tracks, `you.pcm` (the default mic) and `claude.pcm`
// (what the call's own process plays). Both are 16 kHz mono 16-bit little-endian, starting at the same instant.
// It waits for a call to start and ends when the call does. It runs as an app of its own (call_larry.py builds it)
// so that macOS asks for the microphone and system audio in its name, once.
//
// Usage: CallEar <folder> [seconds to wait for a call, default 600]
import AVFoundation
import CoreAudio
import Foundation

let rate = 16000.0
let folder = URL(fileURLWithPath: CommandLine.arguments[1])
let patience = CommandLine.arguments.count > 2 ? Double(CommandLine.arguments[2]) ?? 600 : 600

let logFile: FileHandle? = {
  let url = folder.appendingPathComponent("ear.log")
  FileManager.default.createFile(atPath: url.path, contents: nil)
  return try? FileHandle(forWritingTo: url)
}()
func say(_ text: String) {
  logFile?.write(Data("\(ISO8601DateFormatter().string(from: Date())) \(text)\n".utf8))
}

// MARK: Core Audio's list of processes

func address(_ selector: AudioObjectPropertySelector) -> AudioObjectPropertyAddress {
  AudioObjectPropertyAddress(
    mSelector: selector, mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
}
func number(_ object: AudioObjectID, _ selector: AudioObjectPropertySelector) -> UInt32 {
  var where_ = address(selector)
  var size: UInt32 = 4
  var value: UInt32 = 0
  return AudioObjectGetPropertyData(object, &where_, 0, nil, &size, &value) == noErr ? value : 0
}
func path(of pid: UInt32) -> String {
  var buffer = [CChar](repeating: 0, count: 4096)
  return proc_pidpath(Int32(pid), &buffer, 4096) > 0 ? String(cString: buffer) : ""
}
/// The process holding a call: Claude Code's, with the microphone running.
func callProcess() -> (object: AudioObjectID, pid: UInt32)? {
  var where_ = address(kAudioHardwarePropertyProcessObjectList)
  let system = AudioObjectID(kAudioObjectSystemObject)
  var size: UInt32 = 0
  guard AudioObjectGetPropertyDataSize(system, &where_, 0, nil, &size) == noErr else { return nil }
  var objects = [AudioObjectID](repeating: 0, count: Int(size) / 4)
  guard AudioObjectGetPropertyData(system, &where_, 0, nil, &size, &objects) == noErr else { return nil }
  for object in objects where number(object, kAudioProcessPropertyIsRunningInput) != 0 {
    let pid = number(object, kAudioProcessPropertyPID)
    if path(of: pid).contains("/claude/versions/") { return (object, pid) }
  }
  return nil
}

func name(ofDevice device: AudioObjectID) -> String {
  var where_ = address(kAudioObjectPropertyName)
  var size = UInt32(MemoryLayout<CFString?>.size)
  var value: Unmanaged<CFString>?
  guard AudioObjectGetPropertyData(device, &where_, 0, nil, &size, &value) == noErr, let value else { return "unknown" }
  return value.takeRetainedValue() as String
}
/// The microphones a process has open, by name.
func microphones(of process: AudioObjectID) -> String {
  var where_ = address(kAudioProcessPropertyDevices)
  where_.mScope = kAudioObjectPropertyScopeInput
  var size: UInt32 = 0
  guard AudioObjectGetPropertyDataSize(process, &where_, 0, nil, &size) == noErr, size > 0 else { return "unknown" }
  var devices = [AudioObjectID](repeating: 0, count: Int(size) / 4)
  guard AudioObjectGetPropertyData(process, &where_, 0, nil, &size, &devices) == noErr else { return "unknown" }
  return devices.map(name(ofDevice:)).joined(separator: ", ")
}
func defaultMicrophone() -> String {
  name(ofDevice: number(AudioObjectID(kAudioObjectSystemObject), kAudioHardwarePropertyDefaultInputDevice))
}

// MARK: One track

/// Writes sound at 16 kHz, padded with silence so that a position in the file is a time in the call.
final class Track {
  private let file: FileHandle
  private let name: String
  private let queue: DispatchQueue
  private var converter: AVAudioConverter?
  private var written = 0
  private var loudest: Float = 0
  private let start: UInt64
  private let out = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: rate, channels: 1, interleaved: true)

  init(_ name: String, start: UInt64) throws {
    let url = folder.appendingPathComponent("\(name).pcm")
    FileManager.default.createFile(atPath: url.path, contents: nil, attributes: [.posixPermissions: 0o600])
    file = try FileHandle(forWritingTo: url)
    self.name = name
    self.start = start
    queue = DispatchQueue(label: name)
  }

  func add(_ buffer: AVAudioPCMBuffer, at host: UInt64) {
    queue.sync {
      guard let out, buffer.frameLength > 0 else { return }
      if converter?.inputFormat != buffer.format { converter = AVAudioConverter(from: buffer.format, to: out) }
      let room = AVAudioFrameCount(Double(buffer.frameLength) * rate / buffer.format.sampleRate) + 64
      guard let converter, let made = AVAudioPCMBuffer(pcmFormat: out, frameCapacity: room) else { return }
      var given = false
      converter.convert(to: made, error: nil) { _, status in
        status.pointee = given ? .noDataNow : .haveData
        given = true
        return buffer
      }
      guard made.frameLength > 0, let samples = made.int16ChannelData?[0] else { return }
      let seconds = host > start ? AVAudioTime.seconds(forHostTime: host - start) : 0
      let behind = Int(seconds * rate) - written
      if behind > Int(rate / 10) {
        file.write(Data(count: behind * 2))
        written += behind
      }
      for i in 0..<Int(made.frameLength) { loudest = max(loudest, abs(Float(samples[i])) / 32768) }
      file.write(Data(bytes: samples, count: Int(made.frameLength) * 2))
      written += Int(made.frameLength)
    }
  }

  func close() {
    queue.sync {
      say("\(name): \(Int(Double(written) / rate)) s, loudest \(String(format: "%.3f", loudest))")
      try? file.close()
    }
  }
}

// MARK: The two sources

final class Microphone {
  private let engine = AVAudioEngine()
  private let track: Track
  private var watch: NSObjectProtocol?

  init(_ track: Track) {
    self.track = track
    // The default mic changed or went away: open the new one.
    watch = NotificationCenter.default.addObserver(
      forName: .AVAudioEngineConfigurationChange, object: engine, queue: .main
    ) { [weak self] _ in self?.open() }
  }
  func open() {
    engine.inputNode.removeTap(onBus: 0)
    engine.stop()
    let format = engine.inputNode.outputFormat(forBus: 0)
    guard format.sampleRate > 0 else { return say("mic: none to open") }
    engine.inputNode.installTap(onBus: 0, bufferSize: 4096, format: format) { [track] buffer, time in
      track.add(buffer, at: time.hostTime)
    }
    do {
      try engine.start()
      say("mic: open at \(Int(format.sampleRate)) Hz")
    } catch { say("mic: \(error.localizedDescription)") }
  }
  func close() {
    engine.inputNode.removeTap(onBus: 0)
    engine.stop()
  }
}

final class ProcessSound {
  private var tap = AudioObjectID(kAudioObjectUnknown)
  private var device = AudioObjectID(kAudioObjectUnknown)
  private var reader: AudioDeviceIOProcID?

  /// nil when it is recording, else what failed.
  func open(_ process: AudioObjectID, into track: Track) -> String? {
    let what = CATapDescription(monoMixdownOfProcesses: [process])
    what.isPrivate = true
    what.muteBehavior = .unmuted
    var status = AudioHardwareCreateProcessTap(what, &tap)
    guard status == noErr else { return "no tap (\(status))" }
    var stream = AudioStreamBasicDescription()
    var size = UInt32(MemoryLayout<AudioStreamBasicDescription>.size)
    var where_ = address(kAudioTapPropertyFormat)
    status = AudioObjectGetPropertyData(tap, &where_, 0, nil, &size, &stream)
    guard status == noErr, let format = AVAudioFormat(streamDescription: &stream) else { return "no format (\(status))" }
    let settings: [String: Any] = [
      kAudioAggregateDeviceNameKey: "Call Ear", kAudioAggregateDeviceUIDKey: UUID().uuidString,
      kAudioAggregateDeviceIsPrivateKey: true, kAudioAggregateDeviceTapAutoStartKey: true,
      kAudioAggregateDeviceTapListKey: [
        [kAudioSubTapUIDKey: what.uuid.uuidString, kAudioSubTapDriftCompensationKey: true]
      ],
    ]
    status = AudioHardwareCreateAggregateDevice(settings as CFDictionary, &device)
    guard status == noErr else { return "no device (\(status))" }
    status = AudioDeviceCreateIOProcIDWithBlock(&reader, device, DispatchQueue(label: "tap")) { _, input, time, _, _ in
      guard let buffer = AVAudioPCMBuffer(pcmFormat: format, bufferListNoCopy: input, deallocator: nil) else { return }
      track.add(buffer, at: time.pointee.mHostTime)
    }
    guard status == noErr else { return "no reader (\(status))" }
    status = AudioDeviceStart(device, reader)
    return status == noErr ? nil : "did not start (\(status))"
  }
  func close() {
    if let reader {
      AudioDeviceStop(device, reader)
      AudioDeviceDestroyIOProcID(device, reader)
    }
    if device != kAudioObjectUnknown { AudioHardwareDestroyAggregateDevice(device) }
    if tap != kAudioObjectUnknown { AudioHardwareDestroyProcessTap(tap) }
  }
}

// MARK: One call

AVCaptureDevice.requestAccess(for: .audio) { ok in say("microphone \(ok ? "allowed" : "refused")") }

let began = Date()
var call = callProcess()
while call == nil, Date().timeIntervalSince(began) < patience {
  RunLoop.main.run(until: Date().addingTimeInterval(0.5))
  call = callProcess()
}
guard let call else {
  say("no call started")
  exit(3)
}
say("call: process \(call.pid)")
let start = mach_absolute_time()
do {
  try Data("{\"started\": \(Date().timeIntervalSince1970), \"pid\": \(call.pid)}\n".utf8)
    .write(to: folder.appendingPathComponent("call.json"))
  let you = try Track("you", start: start)
  let claude = try Track("claude", start: start)
  let microphone = Microphone(you)
  let sound = ProcessSound()
  microphone.open()
  say("claude: \(sound.open(call.object, into: claude) ?? "open")")
  // A call that reconnects lets go of the mic for a moment, so it has ended only after 10 s without it.
  var lastSeen = Date()
  var mics = ""
  while Date().timeIntervalSince(lastSeen) < 10 {
    RunLoop.main.run(until: Date().addingTimeInterval(1))
    guard let now = callProcess(), now.pid == call.pid else { continue }
    lastSeen = Date()
    let heard = "call's mic: \(microphones(of: now.object)); recording: \(defaultMicrophone())"
    if heard != mics {
      mics = heard
      say(heard)
    }
  }
  microphone.close()
  sound.close()
  you.close()
  claude.close()
  say("call ended")
  // Exit before the engine is freed: freeing it can wait for ever on a device change that waits for this thread, and
  // a recorder that never ends keeps the next call from being recorded.
  exit(0)
} catch {
  say("cannot write: \(error.localizedDescription)")
  exit(1)
}
