#!/usr/bin/env swift
// Read-only CoreWLAN metadata. No scan, packet injection, network change, SSID or BSSID.
import Foundation
import CoreWLAN

let date = ISO8601DateFormatter()
date.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
var result: [String: Any] = [
    "schema_version": 1,
    "mode": "REAL",
    "captured_utc": date.string(from: Date()),
    "method": "CoreWLAN current-interface read-only metadata",
    "active_scan_performed": false,
    "network_modified": false,
    "ssid_collected": false,
    "bssid_collected": false,
    "sdr_used": false,
    "bandwidth_basis": "OS_REPORTED_CHANNEL_WIDTH_NOT_MEASURED_RF_OCCUPIED_BANDWIDTH",
    "source_attribution": "CURRENT_INTERFACE_METADATA_NOT_A_CONTROLLED_LAB_SOURCE",
    "limits": [
        "The reported channel width is OS metadata, not an RF bandwidth measurement.",
        "Transmit PHY rate is not application throughput or SDR sample rate.",
        "CoreWLAN RSSI is independent from uncalibrated SDR relative power.",
        "A zero RSSI is an API error/disconnected sentinel and is reported as unknown.",
        "No SSID, BSSID, network scan or Wi-Fi reconfiguration is performed."
    ]
]
if let interface = CWWiFiClient.shared().interface() {
    result["interface_present"] = true
    result["power_on"] = interface.powerOn()
    result["service_active"] = interface.serviceActive()
    let rssi = interface.rssiValue()
    let rate = interface.transmitRate()
    result["rssi_dbm"] = rssi == 0 ? NSNull() : rssi as Any
    result["reported_transmit_phy_rate_mbps"] = rate > 0 && rate.isFinite ? rate as Any : NSNull()
    if let channel = interface.wlanChannel() {
        result["status"] = "CURRENT_INTERFACE_METADATA_AVAILABLE"
        result["channel_number"] = channel.channelNumber
        var band = "UNKNOWN"
        var center: Int? = nil
        switch channel.channelBand {
        case .band2GHz:
            band = "2.4_GHZ"
            if (1...13).contains(channel.channelNumber) { center = 2407 + 5 * channel.channelNumber }
            else if channel.channelNumber == 14 { center = 2484 }
        case .band5GHz:
            band = "5_GHZ"
            center = 5000 + 5 * channel.channelNumber
        case .band6GHz:
            band = "6_GHZ"
            // No derived frequency here: special channel plans need separate handling.
        default: break
        }
        var width: Int? = nil
        switch channel.channelWidth {
        case .width20MHz: width = 20
        case .width40MHz: width = 40
        case .width80MHz: width = 80
        case .width160MHz: width = 160
        default: break
        }
        result["band"] = band
        result["band_enum"] = channel.channelBand.rawValue
        result["width_enum"] = channel.channelWidth.rawValue
        result["reported_channel_width_mhz"] = width as Any? ?? NSNull()
        result["derived_primary_channel_center_mhz"] = center as Any? ?? NSNull()
        result["frequency_basis"] = "DERIVED_FROM_OS_BAND_AND_PRIMARY_CHANNEL_NUMBER_NOT_RF_MEASUREMENT"
        result["within_stock_pluto_tuning_range"] = center.map { (325...3800).contains($0) } as Any? ?? NSNull()
    } else {
        result["status"] = "CHANNEL_UNKNOWN"
        result["channel_number"] = NSNull()
        result["band"] = "UNKNOWN"
        result["reported_channel_width_mhz"] = NSNull()
        result["derived_primary_channel_center_mhz"] = NSNull()
        result["within_stock_pluto_tuning_range"] = NSNull()
    }
} else {
    result["status"] = "INTERFACE_UNAVAILABLE"
    result["interface_present"] = false
    result["rssi_dbm"] = NSNull()
}
do {
    let json = try JSONSerialization.data(withJSONObject: result, options: [.prettyPrinted, .sortedKeys])
    FileHandle.standardOutput.write(json)
    FileHandle.standardOutput.write(Data("\n".utf8))
} catch {
    FileHandle.standardError.write(Data("CoreWLAN metadata serialization failed: \(error)\n".utf8))
    exit(1)
}
