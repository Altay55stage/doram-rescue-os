import Foundation
import CoreBluetooth
import CoreWLAN
import CoreLocation
import AppKit
import CryptoKit
import Darwin

// Standard Apple protocol observation, independent of the UHD receive-only SDR.
// CoreBluetooth discovery can send standard scan requests; never call it unless
// --native-requests was explicitly supplied by the Python adapter.
func utc() -> String { ISO8601DateFormatter().string(from: Date()) }
let salt = ProcessInfo.processInfo.environment["DORAM_SENSOR_SALT"] ?? UUID().uuidString
func pseudonym(_ kind: String, _ value: String) -> String {
    String(SHA256.hash(data: Data((salt + ":" + kind + ":" + value).utf8)).map { String(format: "%02x", $0) }.joined().prefix(20))
}
func bluetoothPermission() -> String {
    switch CBManager.authorization {
    case .allowedAlways: return "AUTHORIZED"
    case .denied: return "DENIED"
    case .restricted: return "RESTRICTED"
    case .notDetermined: return "NOT_DETERMINED"
    @unknown default: return "UNKNOWN"
    }
}
func bluetoothInitial() -> [String: Any] {
    ["status": "REQUIRES_NATIVE_SCAN_OPT_IN", "authorization": bluetoothPermission(),
     "source": "CoreBluetooth", "observation_count": 0,
     "note": "Discovery not started: native BLE discovery may send standard scan requests; explicit opt-in required."]
}
// Channel frequencies describe the OS-reported primary channel, never a
// measured RF centre/bandwidth. Preserve unknown enums instead of guessing.
func wifiChannelMetadata(_ channel: CWChannel?) -> [String: Any] {
    guard let channel = channel else {
        return ["channel": NSNull(), "frequency_hz": NSNull(), "announced_width_hz": NSNull(), "channel_band": "UNKNOWN"]
    }
    let number = channel.channelNumber
    let band = channel.channelBand.rawValue
    var mhz: Int? = nil
    if band == 1 && (1 ... 13).contains(number) { mhz = 2407 + 5 * number }
    else if band == 1 && number == 14 { mhz = 2484 }
    else if band == 2 && (1 ... 200).contains(number) { mhz = 5000 + 5 * number }
    else if band == 3 && number == 2 { mhz = 5935 }
    else if band == 3 && (1 ... 233).contains(number) { mhz = 5950 + 5 * number }
    let widths = [1: 20_000_000, 2: 40_000_000, 3: 80_000_000, 4: 160_000_000]
    return ["channel": number > 0 ? number as Any : NSNull(),
            "frequency_hz": mhz.map { $0 * 1_000_000 } as Any? ?? NSNull(),
            "announced_width_hz": widths[channel.channelWidth.rawValue] as Any? ?? NSNull(),
            "channel_band": [1: "2GHZ", 2: "5GHZ", 3: "6GHZ"][band] ?? "UNKNOWN"]
}
func cachedWifi(includeObservations: Bool) -> ([String: Any], [[String: Any]]) {
    guard let interface = CWWiFiClient.shared().interface() else {
        return (["status": "UNAVAILABLE", "source": "CoreWLAN cache", "note": "No Wi-Fi interface available", "observation_count": 0], [])
    }
    guard interface.powerOn() else {
        return (["status": "UNAVAILABLE", "source": "CoreWLAN cache", "note": "Wi-Fi is powered off", "observation_count": 0], [])
    }
    if !includeObservations {
        return (["status": "AVAILABLE", "source": "CoreWLAN", "powered_on": true, "note": "No scan requested or cache enumerated", "observation_count": 0], [])
    }
    guard let networks = interface.cachedScanResults() else {
        return (["status": "UNAVAILABLE", "source": "CoreWLAN cache", "note": "OS scan cache unavailable; no scan triggered", "observation_count": 0], [])
    }
    var devices: [[String: Any]] = []
    var redacted = 0
    for (index, network) in networks.prefix(512).enumerated() {
        // Never export SSID, BSSID, device name, manufacturer payload, or UUID.
        let bssid = network.bssid
        if bssid == nil { redacted += 1 }
        let rssi = network.rssiValue
        var observation: [String: Any] = [
            "id": pseudonym("WIFI_ACCESS_POINT", bssid ?? "redacted-cache-row-\(index)"),
            "kind": "WIFI_ACCESS_POINT", "type_label": "Point d'accès Wi-Fi dans le cache système",
            "rssi_dbm": (-127 ... -1).contains(rssi) ? rssi as Any : NSNull(),
            "last_seen_utc": NSNull(), "observed_at_utc": utc(), "distance_m": NSNull(),
            "confidence": "PROTOCOL_RECORD_OBSERVED_DEVICE_IDENTITY_UNKNOWN",
            "freshness": "UNKNOWN_CACHED_OBSERVATION", "identity_redacted_by_os": bssid == nil,
            "attribution": "NOT_ESTABLISHED", "metadata_source": "CoreWLAN cachedScanResults",
            "bandwidth_scope": "OS_REPORTED_NOT_SDR_MEASURED",
            "frequency_scope": "DERIVED_PRIMARY_CHANNEL_NOT_MEASURED"
        ]
        observation.merge(wifiChannelMetadata(network.wlanChannel)) { _, new in new }
        devices.append(observation)
    }
    return (["status": "OBSERVED", "source": "CoreWLAN cachedScanResults", "observation_count": devices.count,
             "cache_freshness": "UNKNOWN", "identifiers_redacted_by_os": redacted,
             "note": "Cached AP records only; no active Wi-Fi scan, no phone/client census, no physical-device cardinality. BSSID may be hidden by macOS location permissions; no location authorization requested."], devices)
}
func emit(_ result: [String: Any]) {
    if let data = try? JSONSerialization.data(withJSONObject: result, options: [.sortedKeys]),
       let value = String(data: data, encoding: .utf8) { print(value) }
    fflush(stdout)
}
// CoreWLAN can wait on a system service, especially immediately after startup.
// Its cache must never delay Bluetooth initialization or the scan deadline.
final class CachedWifiObservation {
    var sensor: [String: Any] = ["status": "UNAVAILABLE", "source": "CoreWLAN cache",
        "observation_count": 0,
        "note": "Wi-Fi cache did not complete within the observation deadline; no scan triggered."]
    var devices: [[String: Any]] = []
    func start(includeObservations: Bool, completion: @escaping () -> Void) {
        DispatchQueue.global(qos: .utility).async {
            let (sensor, devices) = cachedWifi(includeObservations: includeObservations)
            DispatchQueue.main.async {
                self.sensor = sensor
                self.devices = devices
                completion()
            }
        }
    }
}
func initialResult(wifi: [String: Any], devices: [[String: Any]]) -> [String: Any] {
    return ["mode": "REAL", "created_utc": utc(), "platform": "macOS", "devices": devices,
            "sensors": ["ble": bluetoothInitial(), "wifi": wifi],
            "native_requests_enabled": false, "sdr_transmit_enabled": false,
            "privacy": "Session-salted pseudonyms; no raw identifiers or payloads exported or retained.",
            "counts": ["ble_advertisers": 0, "wifi_access_point_records": devices.count],
            "count_scope": "Observations separated by sensor; not unique physical devices or people."]
}

final class BluetoothObservation: NSObject, CBCentralManagerDelegate {
    var central: CBCentralManager?
    var devices: [String: [String: Any]] = [:]
    let wifi = CachedWifiObservation()
    var result: [String: Any] = [:]
    var ble: [String: Any] = ["status": "ERROR", "source": "CoreBluetooth", "note": "Manager initialization pending", "observation_count": 0]
    var done = false
    var labService: CBUUID?
    var labPeripheral: UUID?
    var scanStarted: TimeInterval?
    var firstLabDiscovery: TimeInterval?
    func start() {
        result = initialResult(wifi: wifi.sensor, devices: [])
        if labService == nil { wifi.start(includeObservations: true) {} }
        central = CBCentralManager(delegate: self, queue: .main,
            options: [CBCentralManagerOptionShowPowerAlertKey: false])
    }
    func centralManagerDidUpdateState(_ manager: CBCentralManager) {
        ble["authorization"] = bluetoothPermission()
        switch manager.state {
        case .poweredOn:
            ble["status"] = "OBSERVED"
            ble["note"] = "Native BLE discovery enabled explicitly; may send standard scan requests. No connection, pairing, GATT read, or advertisement payload export."
            scanStarted = ProcessInfo.processInfo.systemUptime
            ble["scan_started_utc"] = utc()
            manager.scanForPeripherals(withServices: labService.map { [$0] }, options: nil)
        case .unauthorized:
            ble["status"] = "PERMISSION_REQUIRED"
            ble["note"] = "macOS Bluetooth authorization is required; no settings altered."
        case .poweredOff:
            ble["status"] = "UNAVAILABLE"; ble["note"] = "Bluetooth powered off"
        case .unsupported:
            ble["status"] = "UNAVAILABLE"; ble["note"] = "Bluetooth LE unsupported"
        case .resetting, .unknown:
            ble["status"] = "ERROR"; ble["note"] = "Bluetooth state unresolved or resetting"
        @unknown default:
            ble["status"] = "ERROR"; ble["note"] = "Unknown Bluetooth state"
        }
    }
    func centralManager(_ manager: CBCentralManager, didDiscover peripheral: CBPeripheral,
                        advertisementData: [String: Any], rssi RSSI: NSNumber) {
        guard !done, devices.count < 512 else { return }
        if let labPeripheral = labPeripheral, peripheral.identifier != labPeripheral { return }
        if labPeripheral != nil && firstLabDiscovery == nil, let scanStarted = scanStarted {
            firstLabDiscovery = ProcessInfo.processInfo.systemUptime - scanStarted
        }
        let id = pseudonym("BLE_ADVERTISER", peripheral.identifier.uuidString)
        let rssi = RSSI.intValue
        devices[id] = ["id": id, "kind": "BLE_ADVERTISER",
            "type_label": "Annonceur BLE — type d'appareil inconnu",
            "rssi_dbm": (-127 ... -1).contains(rssi) ? rssi as Any : NSNull(),
            "last_seen_utc": utc(), "observed_at_utc": utc(), "distance_m": NSNull(),
            "confidence": "ADVERTISEMENT_OBSERVED_DEVICE_TYPE_UNKNOWN",
            "attribution": "NOT_ESTABLISHED", "freshness": "LIVE_OBSERVATION"]
        // Names, manufacturer data, service payloads and UUIDs are deliberately ignored.
    }
    func finish() {
        guard !done else { return }
        done = true
        if let began = scanStarted {
            ble["scan_elapsed_s"] = ProcessInfo.processInfo.systemUptime - began
        }
        if let elapsed = firstLabDiscovery {
            ble["first_lab_discovery_after_scan_s"] = elapsed
        }
        central?.stopScan()
        ble["observation_count"] = devices.count
        ble["authorization"] = bluetoothPermission()
        if CBManager.authorization == .notDetermined || CBManager.authorization == .denied || CBManager.authorization == .restricted {
            ble["status"] = "PERMISSION_REQUIRED"
            ble["note"] = "macOS Bluetooth authorization not granted; the application does not bypass it."
        }
        var sensors = result["sensors"] as! [String: [String: Any]]
        sensors["ble"] = ble
        sensors["wifi"] = wifi.sensor
        result["sensors"] = sensors
        var all = wifi.devices
        all.append(contentsOf: devices.values)
        result["devices"] = all
        result["counts"] = ["ble_advertisers": devices.count, "wifi_access_point_records": all.count-devices.count]
        result["native_requests_enabled"] = true
        result["status"] = ble["status"]
        result["ended_utc"] = utc()
        emit(result)
        exit(0)
    }
}

// Dedicated opt-in read of the currently associated AP, never the scan cache.
// CoreWLAN exposes getter execution time, not the underlying RF sample timestamp.
// Calling the getter again cannot prove that the driver refreshed its estimate.
func connectedWifiSample() -> [String: Any] {
    let formatter = ISO8601DateFormatter()
    formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    let started = formatter.string(from: Date())
    guard let interface = CWWiFiClient.shared().interface(), interface.powerOn() else {
        return ["read_utc": started, "connected": false, "bssid": NSNull(),
                "channel": NSNull(), "rssi_dbm": NSNull(), "noise_dbm": NSNull()]
    }
    let before = interface.bssid()?.lowercased()
    let channel = interface.wlanChannel()
    let rssi = interface.rssiValue()
    let noise = interface.noiseMeasurement()
    let after = interface.bssid()?.lowercased()
    var result: [String: Any] = ["read_utc": started,
        "connected": interface.serviceActive() && channel != nil && (-127 ... -1).contains(rssi),
        "bssid": before as Any? ?? NSNull(), "bssid_after_read": after as Any? ?? NSNull(),
        "identity_changed_during_read": before != after,
        "interface_name": interface.interfaceName as Any? ?? NSNull(),
        "rssi_dbm": (-127 ... -1).contains(rssi) ? rssi as Any : NSNull(),
        "noise_dbm": (-127 ... -1).contains(noise) ? noise as Any : NSNull(),
        "phy_mode_raw": interface.activePHYMode().rawValue,
        "rf_observed_utc": NSNull()]
    result.merge(wifiChannelMetadata(channel)) { _, new in new }
    return result
}

// Only the explicit UI permission action reaches this delegate. Ordinary reads
// never request authorization or start location updates.
final class WifiLocationPermission: NSObject, CLLocationManagerDelegate {
    let manager = CLLocationManager()
    let output: URL
    var finished = false
    init(output: URL) { self.output = output; super.init() }
    func finish(_ status: String) {
        guard !finished else { return }
        finished = true
        let result: [String: Any] = ["status": status, "created_utc": utc(),
            "source": "CoreLocation authorization", "coordinates_requested": false,
            "note": "Autorisation macOS pour identifier le point d’accès connecté ; aucune coordonnée GPS demandée."]
        if let data = try? JSONSerialization.data(withJSONObject: result, options: [.sortedKeys]) {
            try? data.write(to: output, options: .atomic)
        }
        exit(0)
    }
    func start() {
        manager.delegate = self
        guard CLLocationManager.locationServicesEnabled() else { finish("SERVICES_DISABLED"); return }
        switch manager.authorizationStatus {
        case .authorizedAlways, .authorizedWhenInUse: finish("AUTHORIZED")
        case .denied: finish("DENIED")
        case .restricted: finish("RESTRICTED")
        case .notDetermined: manager.requestWhenInUseAuthorization()
        @unknown default: finish("UNKNOWN")
        }
    }
    func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
        switch manager.authorizationStatus {
        case .authorizedAlways, .authorizedWhenInUse: finish("AUTHORIZED")
        case .denied: finish("DENIED")
        case .restricted: finish("RESTRICTED")
        case .notDetermined: break
        @unknown default: finish("UNKNOWN")
        }
    }
}

let args = CommandLine.arguments
let isDoctor = args.contains("--doctor")
let allowNative = args.contains("--native-requests")
if args.contains("--request-wifi-location") {
    // LaunchServices runs this app in the foreground for the system prompt.
    guard let index = args.firstIndex(of: "--permission-result"), index + 1 < args.count else { exit(2) }
    let output = URL(fileURLWithPath: args[index + 1]).standardizedFileURL
    let allowed = Bundle.main.bundleURL.deletingLastPathComponent().appendingPathComponent("permissions").standardizedFileURL
    guard output.deletingLastPathComponent() == allowed, output.lastPathComponent.hasPrefix("permission_"), output.pathExtension == "json" else { exit(2) }
    let app = NSApplication.shared
    app.setActivationPolicy(.accessory)
    app.activate(ignoringOtherApps: true)
    let permission = WifiLocationPermission(output: output)
    DispatchQueue.main.async { permission.start() }
    DispatchQueue.main.asyncAfter(deadline: .now()+30) { permission.finish("PENDING") }
    app.run()
} else if args.contains("--connected-wifi") {
    let countIndex = args.firstIndex(of: "--samples")
    let intervalIndex = args.firstIndex(of: "--interval")
    let count = countIndex.flatMap { $0 + 1 < args.count ? Int(args[$0 + 1]) : nil } ?? 5
    let interval = intervalIndex.flatMap { $0 + 1 < args.count ? Double(args[$0 + 1]) : nil } ?? 0.8
    guard (5 ... 15).contains(count), interval.isFinite, interval >= 0.5, interval <= 2 else { exit(2) }
    // Never initialize CoreBluetooth or request location authorization here.
    DispatchQueue.global(qos: .utility).async {
        var samples: [[String: Any]] = []
        for index in 0 ..< count {
            samples.append(connectedWifiSample())
            if index + 1 < count { Thread.sleep(forTimeInterval: interval) }
        }
        let result: [String: Any] = ["mode": "REAL", "source": "NATIVE_CONNECTED_WIFI", "samples": samples,
              "rf_timestamp_known": false, "active_scan_requested": false,
              "sdr_transmit_enabled": false]
        if let resultIndex = args.firstIndex(of: "--measurement-result"), resultIndex + 1 < args.count {
            let output = URL(fileURLWithPath: args[resultIndex + 1]).standardizedFileURL
            let allowed = Bundle.main.bundleURL.deletingLastPathComponent().appendingPathComponent("connected_reads").standardizedFileURL
            guard output.deletingLastPathComponent() == allowed, output.lastPathComponent.hasPrefix("measurement_"), output.pathExtension == "json" else { exit(2) }
            guard let data = try? JSONSerialization.data(withJSONObject: result, options: [.sortedKeys]) else { exit(3) }
            do { try data.write(to: output, options: .atomic) } catch { exit(3) }
        } else { emit(result) }
        exit(0)
    }
    // Bound a stalled CoreWLAN service independently of the Python deadline.
    DispatchQueue.main.asyncAfter(deadline: .now()+Double(count)*interval+6) { exit(3) }
    RunLoop.main.run()
} else if isDoctor || !allowNative {
    let wifi = CachedWifiObservation()
    var finished = false
    func finishCache() {
        guard !finished else { return }
        finished = true
        var result = initialResult(wifi: wifi.sensor, devices: wifi.devices)
        result["status"] = isDoctor ? "CHECK_ONLY" : "REQUIRES_NATIVE_SCAN_OPT_IN"
        result["ended_utc"] = utc()
        emit(result)
        exit(0)
    }
    wifi.start(includeObservations: !isDoctor, completion: finishCache)
    DispatchQueue.main.asyncAfter(deadline: .now()+2) { finishCache() }
    RunLoop.main.run()
} else {
    let durationIndex = args.firstIndex(of: "--duration")
    let duration = durationIndex.flatMap { $0+1 < args.count ? Double(args[$0+1]) : nil } ?? 8.0
    guard duration.isFinite && duration >= 1 && duration <= 30 else { exit(2) }
    let observation = BluetoothObservation()
    let environment = ProcessInfo.processInfo.environment
    if args.contains("--lab-scope") {
        guard let service = environment["DORAM_BLE_LAB_SERVICE"], let _ = UUID(uuidString: service),
              let peripheral = environment["DORAM_BLE_LAB_PERIPHERAL"], let identity = UUID(uuidString: peripheral) else { exit(2) }
        observation.labService = CBUUID(string: service)
        observation.labPeripheral = identity
    }
    observation.start()
    signal(SIGTERM, SIG_IGN)
    let signalHandler = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
    signalHandler.setEventHandler { observation.finish() }
    signalHandler.resume()
    DispatchQueue.main.asyncAfter(deadline: .now()+duration) { observation.finish() }
    RunLoop.main.run()
}
