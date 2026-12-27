# DORaM Rescue OS FINAL

DORaM (Drone for Observation, Rescue and Monitoring) is a local research prototype for inspecting radio observations on a map. It was developed for the Master Internet of Things, under the supervision of François Spies. It helps an operator compare measurements and assess whether the available evidence supports a search area.

The operational view combines live receiver status, spectrum, Wi-Fi readings, eligible radio evidence, receiver position and mapped uncertainty. SDR operation is receive-only. A radio observation alone cannot establish that a smartphone or a person is present. The interface abstains when observations cannot support source identification, distance, location or direction.

## Run locally

Requirements include Python 3.11+ with NumPy and Node.js for the JavaScript checks. The measured radio configuration used macOS ARM64, a USRP B200mini with UHD 4.11, and RX2. GNU Radio and the native Swift adapters are optional where supported.

```sh
./doram setup --install
./doram test
./doram start --no-browser
```

Open [Rescue OS](http://127.0.0.1:8765/rescue-os.html). The server binds to loopback by default. Local test data and runtime files are written under `data/`. Shut down with `./doram stop`. For a supported radio configuration, see [installation](docs/INSTALL.md). Laboratory tests are separate from the operational view.

## Extended receive sessions

The standard acquisition policy retains all raw I/Q. Set `DORAM_B200MINI_BASELINE_IQ_EVERY=16` for selective retention of baseline windows during adaptive acquisition. Fast profiles, fallback, gain changes and the first window at each channel still retain their samples. A derived-only receipt includes the sample digest, timing and measurements. Replay from raw samples requires a retained I/Q file.

The archive directory limit defaults to 14,000 and can be set with `DORAM_B200MINI_ARCHIVE_LIMIT` (1–50,000). The 3 GiB disk reserve remains enforced. Previously archived observations are preserved. [Measured release results](docs/MEASURED_RELEASE.md)

## Interface

The screenshots show the idle operational view with no receiver position and no recorded observations. [Desktop](docs/images/idle-desktop.png) · [Mobile](docs/images/idle-mobile.png)

## What was measured

The [measured release results](docs/MEASURED_RELEASE.md) distinguish the v1.0 endurance reference, newer receiver experiments, and the mathematical validation of location estimates. The source archive includes reproducibility instructions. Actual RF capability depends on the receiver, transport, antenna and verified experimental reference.

This release candidate excludes private captures, radio identifiers, public-release credentials, original student reports, external model weights and environment caches. Measurement statements can be checked against the separate private evidence archive. The staged-source checks prove software behavior without access to that archive.

## Documentation

- [Installation](docs/INSTALL.md)
- [Operator guide](docs/OPERATOR.md)
- [Architecture and API](docs/ARCHITECTURE_API.md)
- [Experiments and reproduction](docs/EXPERIMENTS.md)
- [Rights, dependency notices and privacy](docs/PUBLICATION_REVIEW.md)
- [Release changes](CHANGELOG.md)

Contributions include the operational mapping and evidence pipeline, provenance and uncertainty controls, SDR observation, compatibility gates and tests. The project builds on earlier DORaM contributions by Guillaume Greder, Lina El Amrani, Ugo Chassignol and Aminata Yabré. See the academic report for a detailed comparison. This staged repository is local pending the rights review described above.

The existing map starts a receive mission without a drawn perimeter. A receiver fix can supply a configurable planning boundary. Read the [scientific comparisons](docs/DORAM_FINAL_CONTRIBUTIONS.md).

## Research highlights

- **Receive continuity.** A 30-minute historical B200mini run published 6,198 real windows and sampled for 87.13% of mission time, across alternating profiles. This is measured receive time across profiles. Per-channel coverage and detection rates require their own measurements.
- **Evidence fusion.** In an annotated synthetic benchmark of 80 windows, F1 was 31.12% for DSP, 35.59% for TorchSig and 79.49% for the agreement rule. False positives fell from 289 to 14 and false negatives rose from 12 to 18.
- **Location uncertainty.** The estimator gates spatial output on admissible position and measurement evidence. Simulation quantifies the trade-off between uncertainty, abstention and spatial error. Physical accuracy remains open.

[Reproduce and contribute](CONTRIBUTING.md) · [Results and conditions](docs/DORAM_FINAL_CONTRIBUTIONS.md) · [French overview](README.fr.md) · [Citation](CITATION.cff)

The authored demo videos and private evidence are supplied separately with the academic delivery.
