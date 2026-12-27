# Experimental reproduction

## Local operational checks

```sh
./doram test
./doram validate --profile autonomous
./doram start --no-browser
```

Verify the receiver and a current position in the browser, start a mission from the map, observe the state, then stop. Record settings, conditions, timing scope, phase transitions and the limitations of each observation. The autonomous profile contains software references. A successful autonomous invocation does not constitute new RF evidence.

## Grounded measurements

- **RF window** — document hardware, RX port, sample rate, usable band, gain, clipping, spectral method and checksum. Treat an off-window emission or a width touching a filter edge as incomplete.
- **Wi-Fi** — collect fresh readings from the connected, authorized reference access point. Record repeats and station position separately. When comparing SDR with Wi-Fi native results, distinguish the primary-channel frequency from the channel center and announced width.
- **BLE** — use a controlled laboratory advertiser and matched ON/OFF intervals. Count CRC-valid reference packets and keep ambient observations separate. A missing packet is uninformative outside an observed interval.
- **Geographic estimates** — calibrate against known distances, then test independent positions in a common frame. Save both strong and failed cases. Report uncertainty coverage and abstention separately from accepted-case error.
- **Endurance** — obtain start and stop times, periodic coverage counters, observed errors and measured resource usage. Do not extrapolate availability across periods without measurements.

The clean source version intentionally omits private I/Q and the archive for historical integrity checks. `./doram verify-history` belongs to the original authorized archive. The small Wi2SAR reference fixture is included under its upstream notice. NVIDIA references and pretrained checkpoint weights require approved external acquisition and are not bundled.

The `./doram verify-history` command requires the private historical manifest and archives. For an extracted source package, run `shasum -a 256 -c SOURCE_SHA256SUMS` to verify the distributed files.

## B200mini adaptive profiles

The local operational search requests 1 MS/s (SC16) for most observations, 4 MS/s (SC8) for BLE advertising, and 10 MS/s (SC8) for the compatible TorchSig model. Rates are read back and only one profile receives at a time. The controller discards invalid buffers and returns to the baseline before retrying an enhanced profile in a later batch. This creates different time coverage across the three profiles. A model worker requires its expected external model, usable runtime and a compatible input window. A CRC-valid ambient advertisement does not establish device identity, connection state or human presence.

## Receive-only GNU Radio checks for E-UTRA bands

With GNU Radio and UHD in the local environment, stop app acquisition before starting the bounded flowgraph. Configure the serial in the local environment according to the installation guide.

```sh
build_dir="$(mktemp -d)"
grcc -o "$build_dir" experiments/gnuradio/b200mini_rx_slice.grc
python experiments/gnuradio/run_b200mini_rx_slice.py \
  "$build_dir/b200mini_rx_slice.py" "$build_dir/lte-energy" \
  --lte-downlink-band 1 --center-hz 2140000000
```

Band 1, 7 and 20 scopes use the E-UTRA downlink allocations. The receipt gives the actual tuned frequency, sample rate, configured RF filter, admitted FFT bins, unit-relative power and I/Q checksum. The interior FFT width uses a conservative guard and does not establish receiver sensitivity over that width. The default 1 MS/s is a partial view. A valid slice can show energy in a standardized frequency allocation. Attribution to LTE, carrier width, equipment identity and 4G+ require independent measurements and remain unknown. There is no SNR measurement without a source-off reference. [ETSI TS 136 101, table 5.5-1](https://www.etsi.org/deliver/etsi_ts/136100_136199/136101/15.26.00_60/ts_136101v152600p.pdf)

## Paired gateway and RF replay experiments

The paired gateway script checks the connected interface and requests explicit confirmation that the operator controls the private default gateway. With the SDR idle in Rescue OS, use the compiled receive-only GNU Radio flowgraph and the local Wi-Fi interface name. Output paths must be local and newly created.

```sh
python experiments/gnuradio/compare_wifi_traffic.py ./results/cooperative-wifi \
  --graph ./build/b200mini_rx_slice.py --interface en0 --confirm-own-router
python experiments/gnuradio/compare_wifi_traffic.py ./results/cooperative-wifi
```

The first command records the randomized paired experiment. The second analyzes archived inputs including their original randomization seed. Width and power apply to the observed slice. The gateway RTT measures network response. It cannot establish when or whether the SDR detected a response. These scripts require NumPy and Matplotlib for plots.

With permission to access the relevant physical archives, the BLE and LTE analyses run offline. SciPy supports the channel resampling and bandwidth estimates. Example paths point to separately retained inputs.

```sh
python experiments/characterize_ble_reference.py \
  --receipt ./private/controlled-beacon/decoder-results.json \
  --capture-root ./private --output ./results/ble-replay
python experiments/lte_pss_reference.py ./private/reception-A/ ./private/reception-B/
```

The BLE replay requires a verified laboratory marker and uses the receiver clock for relative frequency. The LTE PSS check tests repeated public synchronization reference sequences on the observable raster. An unknown label can reflect bandwidth, signal strength, clock offset or capture continuity limitations.
