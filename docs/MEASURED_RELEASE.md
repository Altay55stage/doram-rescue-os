# Measured release results

On a MacBook Pro using a B200mini over USB 2.0, v1.0 ran for 1800.1 seconds with 5580 real I/Q windows and 80.13% sampled time. It processed 52 TorchSig MPS inferences and verified 26 ambient BLE advertising packets with valid CRC.

## v1.1 targeted real trial

The v1.1 trial ran for 300.1 seconds and published 1,046 physical I/Q windows. Its samples covered 85.81% of elapsed time. The stored I/Q hashes were checked for 1,046 windows. The real browser trial checked desktop and mobile, and the search stopped with the receiver connected.

| Combined operation | v1.0 five-minute reference segment | v1.1 targeted trial |
|---|---:|---:|
| Elapsed time | 295.3 s | 300.1 s |
| Physical I/Q windows | 780 | 1,046 |
| Sampled time fraction | 67.36% | 85.81% |
| TorchSig MPS inferences | 16 | 22 |
| Ambient BLE advertisements with valid CRC | 6 | 7 |

The integrated MPS inference rate changed by a factor of 1.35 in this comparison. The reference uses the latest v1.0 poll before the v1.1 endpoint. Ambient traffic was uncontrolled. The trials measure scheduling and processing, with no independent class truth. The v1.0 30-minute trial remains the endurance reference. A second 30-minute run would exceed the available disk budget for retaining all raw I/Q files.

## RF experiments

GNU Radio recorded 4 physical slices of standardized downlink allocations (2 on band 1, 2 on band 7). Their source and protocol remain unknown. The measurements have no cooperative LTE traffic reference. The 3 physical 5 GHz Wi-Fi channel slices cover only part of the channel. The complete 20 MHz and 40 MHz widths, cellular aggregation and device attribution remain unvalidated.

The authorized laboratory beacon alternated ON and OFF. Offline decoding of physical captures produced these window-level results.

| Advertising channel | ON with verified marker | OFF with verified marker |
|---|---:|---:|
| 37 | 4/4 | 0/4 |
| 38 | 4/4 | 0/4 |
| 39 | 0/4 | 0/4 |

An ON window without a marker is a non-detection at window level. The actual number of packets transmitted is unknown. A causal response to active discovery, connected Bluetooth and same-link hopping remain unconfirmed.

## Scope of the source archive

The private project retains the original timestamps, RF inputs and checksums. The source archive contains the implementation and reproduction instructions. The mathematical localization checks use independent numerical references. Field accuracy, calibrated antenna gain and human presence are outside the demonstrated measurements.

## v1.2 real endurance and reference experiments

The B200mini remained connected for 1800.1 seconds with 6,198 real windows and 87.13% sampled time. The archive verifies the SHA-256 hashes of 665 retained files. The interval contains 5,534 derivative-only receipts. The profiles alternated. The integrated model completed 36 MPS inferences and verified 66 ambient BLE advertisements with valid CRC. Results show execution and observation availability. Classification accuracy and the number of ambient devices require independent references. Desktop and mobile Chrome rendered the spectrum and waterfall.

The cooperative Wi-Fi gateway study compared six pairs of one-second slices at 5.220 GHz. All 72 ICMP packets received responses. The paired mean of the 90th-percentile power difference was minus 0.108 dB within the observed slice, with two-sided p=0.60. Four new receive-only slices in LTE downlink allocations did not pass the tested PSS rule, so their protocol remains unknown. A laboratory BLE replay verified 22 packets with the expected marker, with 20 defensible 99% bandwidth measurements. The bandwidth estimator abstains on three previously unstable 12 dB numerical cases.

During real reception, 12 authenticated HTTPS loopback reads completed with a median RTT of 17.23 ms. Separate physical network testing and validation over cellular remain open. The optional camera preview has software checks only. Instrumental antenna calibration, connected Bluetooth attribution and physical positioning accuracy remain open.
