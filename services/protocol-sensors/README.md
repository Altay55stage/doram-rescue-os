# Native protocol sensors

This adapter is separate from the B200mini energy detector. It uses Apple's existing macOS frameworks; no Python package or Conda installation is required. A local Swift helper is compiled into `.build/DORaMSensors.app`. The helper has Bluetooth usage descriptions in its bundle and embedded executable Info.plist. No distribution certificate, privilege escalation, system configuration change, or privacy bypass is used.

## Default behavior

`protocol_sensors.scan(duration_s=8, stop_event=None, allow_native_requests=False)` reads `CoreWLAN.cachedScanResults()` and checks static Bluetooth authorization. It **does not** start BLE discovery or a new Wi-Fi scan. `doctor()` does not even enumerate the Wi-Fi cache. The AP cache is real protocol data, but its capture time/freshness is unknown; `last_seen_utc` is null. A cache row is not proof of a currently nearby router, smartphone, or person. Multiple AP records may belong to one physical router.

BLE discovery requires explicit `allow_native_requests=True`. CoreBluetooth may send ordinary protocol scan requests; this is not guaranteed passive reception. The B200mini remains receive-only. Enable native discovery only within an authorized test protocol. The helper never connects, pairs, reads GATT characteristics, starts a hotspot, transmits SDR samples, injects frames, or changes permissions. The user may receive the ordinary macOS Bluetooth permission prompt when explicitly enabling discovery. No macOS location permission is requested.

AP entries or BLE advertisers have conservative type labels. No smartphone model, manufacturer, person identity, physical distance, or location is inferred. RSSI comes from the native protocol sensor and is reported in dBm, unlike uncalibrated SDR power.

## Privacy and data model

- Identifiers are SHA256 pseudonyms with a fresh random salt for every call. They cannot be linked across calls by this adapter.
- SSID, BSSID, Bluetooth UUID, device names, manufacturer payloads and frame contents are not exported or saved.
- If macOS redacts the AP BSSID, each cache row receives a session-local row pseudonym; no identity recovery is attempted.
- `counts.ble_advertisers` and `counts.wifi_access_point_records` remain separate. Neither is a count of physical devices or people.
- Missing permission, powered-off sensors, unsupported platforms, native failures and cancellation return explicit statuses, with no simulated fallback.
- The adapter does not persist results. API callers must apply their retention policy.

## Local commands

```sh
python services/protocol-sensors/protocol_sensors.py --build
python services/protocol-sensors/protocol_sensors.py --doctor
python services/protocol-sensors/protocol_sensors.py
```

The third command reads the existing Wi-Fi cache only. The optional `--allow-native-requests --duration 8` enables native BLE discovery explicitly for an authorized test; it may cause macOS to request Bluetooth permission. Discovery is bounded to 1–30 seconds. Cancellation terminates the helper cleanly when possible. Runtime results and output size are bounded.

Linux/BlueZ and monitor-mode Wi-Fi adapters are future implementations behind `ProtocolSensorAdapter`; Linux currently returns `UNAVAILABLE`, not fabricated devices. Raspberry Pi needs its own native adapter and physical validation.

## Executed validation — 5 November 2026

Swift 6.2 compiled the helper on Apple Silicon using the installed Apple SDK. Real `--doctor` execution reported Wi-Fi powered on and Bluetooth authorization `NOT_DETERMINED`. Default cache observation returned 24 AP cache records at that instant; macOS redacted all their BSSIDs. Capture freshness and distance stayed unknown. No BLE discovery, new Wi-Fi scan, or authorization prompt was triggered. Eight Python tests passed for validation, privacy filtering, opt-in gating, changing session salts, cancellation, error handling and unavailable Linux behavior. Native BLE discovery remains unvalidated because it was not enabled.

**Dependencies installed: none.** The newly built native module uses pre-existing Swift and the Foundation, CoreBluetooth, CoreWLAN and CryptoKit frameworks.

## Official API references

- [Apple: cachedScanResults](https://developer.apple.com/documentation/corewlan/cwinterface/cachedscanresults%28%29): snapshot from the system scan cache.
- [Apple: scanForNetworks](https://developer.apple.com/documentation/corewlan/cwinterface/scanfornetworks%28withssid%3A%29): broadcast scan behavior, intentionally unused.
- [Apple: BLE discovery callback](https://developer.apple.com/documentation/corebluetooth/cbcentralmanagerdelegate/centralmanager%28_%3Adiddiscover%3Aadvertisementdata%3Arssi%3A%29).
- [Apple: scanForPeripherals](https://developer.apple.com/documentation/corebluetooth/cbcentralmanager/scanforperipherals%28withservices%3Aoptions%3A%29).
- [Apple: NSBluetoothAlwaysUsageDescription](https://developer.apple.com/documentation/bundleresources/information-property-list/nsbluetoothalwaysusagedescription).

The installed Apple CoreWLAN SDK headers also document BSSID redaction when location authorization is unavailable.
