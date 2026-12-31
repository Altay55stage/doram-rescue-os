# DORaM Rescue OS

**Drone for Observation, Rescue and Monitoring** — a receive-only radio research platform that turns bounded RF observations into **traceable, uncertainty-aware search decisions** on an interactive map.

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![SDR](https://img.shields.io/badge/SDR-USRP%20B200mini%20%7C%20UHD%204.11-0D9488)
![Wi-Fi](https://img.shields.io/badge/Wi--Fi%20Monitor-RT3070%20%7C%20Radiotap-1D4ED8)
![Mode](https://img.shields.io/badge/RF%20Mode-Receive--Only-16A34A)
![Program](https://img.shields.io/badge/MSc%20IoT-UFR%20STGI%20Montb%C3%A9liard-0F172A)

> **Core scientific principle:** a radio signal alone never proves human presence. Every result retains its exact provenance (**`REAL`**, **`REPLAY`**, **`SIMULATION`**), and the system **explicitly abstains** when evidence cannot support identification, distance, direction, or a candidate zone.

Developed by **Altay Çevik** (Master 2 IoT, Université de Franche-Comté / UFR STGI Montbéliard), supervised by **François Spies**.

---

## Interface preview

| Desktop Control Center | Mobile view |
| :---: | :---: |
| ![DORaM Rescue OS Desktop](docs/images/idle-desktop.png) | ![DORaM Rescue OS Mobile](docs/images/idle-mobile.png) |

*Idle operational view with no private position or recorded captures. A live search adds a configurable 50 m planning perimeter (never a measured RF range) around the receiver.*

---

## Architecture

```mermaid
flowchart LR
    subgraph RX["Dual Receive Chain (RX-only)"]
        B200["USRP B200mini (RX2)<br/>UHD · I/Q streams"]
        RT["D-Link RT3070<br/>Monitor Mode · Radiotap (SSH)"]
        NAT["Native Wi-Fi / BLE<br/>& Receiver Position"]
    end
    subgraph PROC["Analysis & Fusion"]
        DSP["DSP · FFT / PSD<br/>Bandwidth Checks"]
        BLE["Blue Dragon<br/>BLE CRC-24"]
        AI["TorchSig YOLO11n<br/>PyTorch MPS / CPU"]
        GATE["Provenance, Uncertainty<br/>& Abstention Gate"]
    end
    UI["DORaM Rescue OS<br/>OpenStreetMap · Spectrum · Waterfall<br/>Zones · Warm/Cold · Reports"]

    B200 --> DSP & BLE & AI
    RT --> GATE
    NAT --> GATE
    DSP & BLE & AI --> GATE
    GATE --> UI
```

- **Host (macOS ARM64):** UHD B200mini (`RX2`), DSP, Blue Dragon BLE decoder, TorchSig YOLO11n (PyTorch MPS), localization & Rescue OS web UI.
- **Secondary Wi-Fi sensor (Ubuntu ARM64 VM via SSH key):** D-Link DWA-127 A1 (`rt2800usb`, monitor mode + Radiotap RSSI) for protocol-level frame timestamps.
- **Zero private secrets:** key-only SSH, no stored passwords, loopback-bound server by default.

---

## Scientific visuals

### 1. Real GNU Radio spectrum & waterfall (`REAL` · B200mini `RX2`, 5,220 MHz, 10 MS/s)
![Real B200mini GNU Radio spectrum and waterfall](docs/images/spectrum-waterfall-gnuradio.png)

### 2. 30-minute endurance test (`REAL` · 6,198 windows, 87.13% cumulative receive time)
![B200mini 30-minute endurance](docs/images/v12-endurance.png)

### 3. Trilateration & uncertainty bounds (`SIMULATION`)
![Simulated trilateration A/B](docs/images/trilateration-ab.png)

---

## Key results (evidence modes strictly separated)

| Experiment / Benchmark | Mode | Measured result | Limit / trade-off |
|---|---|---|---|
| **B200mini 30-min endurance (RX2)** | `REAL` | **6,198 windows** · **87.13%** cumulative receive time · 665 raw I/Q kept | Sequential slices, not full 20–80 MHz instantaneous capture |
| **Dual-receiver Wi-Fi upload (2,462 MHz)** | `REAL` | **+26.43 dB** median P95 delta · client To-DS **4 → 132** (pair 1) | Clock offset estimated post-capture (2.36 ms residual, 61.4% ambient occupancy) |
| **Locked unconnected phone (OFF / ON / OFF)** | `REAL` | BLE CRC-24: **70 → 129 → 58** · passive probes: 28 / 6 / 6 | Randomized MAC/RPA — source identity remains indeterminate |
| **BLE advertising decode (Blue Dragon)** | `REPLAY` | Valid CRC-24 advertisements across ch. 37, 38, 39 | Legacy advertising only; connected Classic/hopping require HCI |
| **LTE PSS synchronization (2 public files)** | `REPLAY` | **10/10** blocks matched in each recording (0/10 BLE control) | Blocks come from the same public recording (not independent trials) |
| **DSP + TorchSig AI fusion (80 windows)** | `SIMULATION` | F1: **31.12% → 79.49%** · false alerts **289 → 14** | Missed events increased **12 → 18** |
| **Strong-reflection guard (64 trials)** | `SIMULATION` | Target coverage: **0/64 → 58/64** (5 abstentions) · RMSE **2.17 → 0.70 m** | Moderate simultaneous-fault case remains hard (8.1% coverage) |

---

## Quick start

Requirements: Python 3.11+ with NumPy and Node.js (for JS tests). Optional hardware: USRP B200mini (UHD 4.11+), GNU Radio, D-Link RT3070 monitor adapter.

```sh
git clone https://github.com/Altay55stage/doram-rescue-os.git
cd doram-rescue-os
./doram setup --install
./doram test
./doram start --no-browser
```

Open `http://127.0.0.1:8765/rescue-os.html`. Stop cleanly with `./doram stop`.

Useful environment variables:
- `DORAM_B200MINI_ARCHIVE_LIMIT` — capture archive cap (3 GiB free-space reserve always enforced).
- `DORAM_B200MINI_BASELINE_IQ_EVERY=16` — selective raw I/Q retention for long sessions (always retains fast profiles, fallbacks, gain changes, and first window per channel).

---

## Documentation

- [Installation](docs/INSTALL.md)
- [Operator guide](docs/OPERATOR.md)
- [Architecture and API](docs/ARCHITECTURE_API.md)
- [Experiments and reproduction](docs/EXPERIMENTS.md)
- [Measured release results](docs/MEASURED_RELEASE.md)
- [Rights, dependency notices and privacy](docs/PUBLICATION_REVIEW.md)
- [Release changes](CHANGELOG.md)

## Earlier DORaM work & scope

This project builds on earlier student contributions in the DORaM series by **Guillaume Greder** (2024), **Lina El Amrani** (2025), **Ugo Chassignol** (2026), and **Aminata Yabré** (2026). All private captures, radio identifiers, local IPs, credentials, student reports, and external model weights are excluded from this public repository.

## Citation

If you reference this prototype in academic work, please see [CITATION.cff](CITATION.cff).
