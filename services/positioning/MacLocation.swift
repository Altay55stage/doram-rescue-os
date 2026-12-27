import Foundation
import CoreLocation
import AppKit

func emit(_ result: [String: Any]) {
    if let data = try? JSONSerialization.data(withJSONObject: result, options: [.sortedKeys]),
       let text = String(data: data, encoding: .utf8) { print(text) }
    fflush(stdout)
}

final class LocationProbe: NSObject, CLLocationManagerDelegate {
    let manager = CLLocationManager()
    var done = false
    func finish(_ status: String, fields: [String: Any] = [:]) {
        guard !done else { return }
        done = true
        manager.stopUpdatingLocation()
        var result: [String: Any] = ["mode": "REAL", "source": "MACOS_CORELOCATION", "status": status]
        fields.forEach { result[$0.key] = $0.value }
        emit(result)
        exit(0)
    }
    func start() {
        guard CLLocationManager.locationServicesEnabled() else {
            finish("PERMISSION_REQUIRED", fields: ["reason": "System Location Services disabled"])
            return
        }
        manager.delegate = self
        manager.desiredAccuracy = kCLLocationAccuracyBest
        manager.distanceFilter = kCLDistanceFilterNone
        handleAuthorization()
    }
    func handleAuthorization() {
        switch manager.authorizationStatus {
        case .denied, .restricted:
            finish("PERMISSION_REQUIRED", fields: ["reason": "macOS Location authorization not granted"])
        case .notDetermined:
            manager.requestWhenInUseAuthorization()
            // CoreLocation manages the ordinary OS authorization prompt.
            manager.startUpdatingLocation()
        case .authorizedAlways, .authorizedWhenInUse:
            manager.startUpdatingLocation()
        @unknown default:
            finish("UNAVAILABLE", fields: ["reason": "Unknown Location authorization state"])
        }
    }
    func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) { handleAuthorization() }
    func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        guard let fix = locations.last else { return }
        let age = Date().timeIntervalSince(fix.timestamp)
        let c = fix.coordinate
        guard c.latitude.isFinite, c.longitude.isFinite,
              (-90...90).contains(c.latitude), (-180...180).contains(c.longitude),
              fix.horizontalAccuracy.isFinite, fix.horizontalAccuracy >= 0,
              age >= -5, age <= 30 else { return }
        var fields: [String: Any] = ["latitude_deg": c.latitude, "longitude_deg": c.longitude,
            "horizontal_accuracy_m": fix.horizontalAccuracy, "timestamp_s": fix.timestamp.timeIntervalSince1970,
            "accuracy_semantics": "CoreLocation horizontalAccuracy radius; not a calibrated one-sigma value",
            "provider_details": "System-fused location; Wi-Fi/GNSS/cellular contribution is not exposed by this helper"]
        if fix.verticalAccuracy.isFinite, fix.verticalAccuracy >= 0, fix.altitude.isFinite {
            fields["altitude_m"] = fix.altitude
            fields["vertical_accuracy_m"] = fix.verticalAccuracy
        }
        finish("FIX", fields: fields)
    }
    func locationManager(_ manager: CLLocationManager, didFailWithError error: Error) {
        let code = (error as NSError).code
        if code == CLError.denied.rawValue {
            finish("PERMISSION_REQUIRED", fields: ["reason": "macOS Location authorization denied"])
        } else if code != CLError.locationUnknown.rawValue {
            finish("UNAVAILABLE", fields: ["reason": "CoreLocation failure", "native_error_code": code])
        }
    }
}
let timeout = CommandLine.arguments.dropFirst().first.flatMap(Double.init) ?? 10
let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let probe = LocationProbe()
DispatchQueue.main.async { probe.start() }
DispatchQueue.main.asyncAfter(deadline: .now() + max(1, min(timeout, 30))) {
    probe.finish("TIMEOUT", fields: ["reason": "No recent system position before deadline"])
}
app.run()
