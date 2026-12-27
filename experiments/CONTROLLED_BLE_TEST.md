# Controlled BLE reception experiment on macOS

This standalone experiment advertises **this Mac's own** temporary BLE beacon,
then stops it. It does not wake, connect to, or pair with other devices. The
Pluto stays receive-only. The web application's normal startup does not launch
this transmitter.

The operator must keep the Mac, receiver, antenna, and surrounding devices fixed
for the entire test. Bluetooth advertising is controlled through Apple's
`CBPeripheralManager`, including acknowledgement of start and confirmation of
stop. macOS schedules advertising on a best-effort basis; acknowledgement alone
does not prove a packet was received over the air.

## Build and run

Requires Apple's Swift compiler and a Python environment containing NumPy. The
normal DORaM server and Pluto reception must already be running. No dependencies
are installed by the experiment.

Create `experiments/.build/DORaMTestBeacon.app/Contents/MacOS`, and an
`Info.plist` in its `Contents` directory containing the bundle identifier
`org.doram.ControlledTestBeacon`, executable `DORaMTestBeacon`, and Bluetooth
usage descriptions explaining transmission of a temporary research beacon.
Compile:

```sh
swiftc experiments/ControlledBLEBeacon.swift \
  -framework Foundation -framework CoreBluetooth \
  -Xlinker -sectcreate -Xlinker __TEXT -Xlinker __info_plist \
  -Xlinker experiments/.build/DORaMTestBeacon.app/Contents/Info.plist \
  -o experiments/.build/DORaMTestBeacon.app/Contents/MacOS/DORaMTestBeacon
python experiments/controlled_ble_test.py --run-controlled-source
```

macOS may require Bluetooth authorization for this helper. The runner aborts
if Bluetooth is unavailable, acknowledgements time out, settings change,
captures clip, or three fresh captures per phase are not obtained. The helper
stops advertising on normal exit, input closure, and after a five-minute limit.
An interrupted run is recorded as incomplete/error, not as a valid comparison.

## Measurement

Sequence: **OFF / ON / OFF / ON**, three fresh intermittent Pluto captures per
phase. Each capture must begin after the acknowledged transition plus two
seconds of settling time. Receiver frequency, sampling rate, analog bandwidth,
and manual gain are fixed throughout.

The runner verifies the saved I/Q SHA-256, discards the first 32,768 samples,
and forms 2,048-sample Hann-windowed FFT frames. It integrates energy in the
2,401–2,403 MHz band around the BLE advertising channel at 2,402 MHz. For each
frame:

`power = sum(abs(FFT(window * IQ))[selected_bins] ** 2) / (N * sum(window ** 2))`

It records median, 95th percentile, maximum and all frame powers in relative
decibels. These are **not calibrated dBm or protocol RSSI**. Display spectra,
which are normalized separately per capture, are not used in this comparison.

Reports are stored in `data/experiments/controlled_ble_*.json`. The receiver
retains only its recent I/Q files; the report preserves the measured band powers
and hashes but does not archive every original I/Q buffer.

## Interpretation

Compare both ON phases against their preceding OFF phases. An isolated maximum
does not establish attribution: other emitters remain uncontrolled, and short
intermittent windows can miss the beacon. Frames within one capture are not
independent experimental repetitions. No percentage confidence, device
identity, distance, human presence, or localization success is inferred.

Source API reference:
https://developer.apple.com/documentation/corebluetooth/cbperipheralmanager/startadvertising(_:)
