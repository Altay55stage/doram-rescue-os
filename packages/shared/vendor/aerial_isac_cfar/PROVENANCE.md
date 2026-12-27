# NVIDIA CPU CA-CFAR subset

- Repository: https://github.com/NVIDIA/aerial-isac-sdk
- Revision: `c8c4f2ceadddccd744165030de7ed379a9ad0db8` (SDK version 1.1.0).
- Original source: https://github.com/NVIDIA/aerial-isac-sdk/blob/c8c4f2ceadddccd744165030de7ed379a9ad0db8/src/aerial_isac/sensing/peak.py
- Original source SHA-256: `91966422ca6f699f9a37e913582f72e59e6d83448eb4caf643a8b40b8e60c775`.
- Original LICENSE SHA-256: `9da102f8515e186b0e18c5007a5a1727bc6b443b560f58b77873b7a6e680de4b`; included unchanged as `LICENSE`.
- Source file SPDX license: Apache-2.0; original copyright and license header retained.
- Upstream NOTICE files found in pinned tree: `[]`. The local NOTICE is a derivative attribution, not an upstream file.

## Exact extraction

Retained verbatim function/class bodies, in upstream order:
`_broadcast_per_axis, _pfa_at_factor, _training_count, ca_cfar_threshold_factor, _CfarWindow, _cfar_window, ca_cfar, _box_mean`.
The two upstream type aliases `IntOrTuple` and `BoolOrTuple` are retained.
Unused functions, GPU dispatch, package imports and unrelated module documentation are omitted.

Two CPU specialization changes:

1. In `_cfar_window`, `_backend.array_namespace(spectrum)` is replaced with
   `np, {"device": "cpu"}`. NumPy 2 implements the array-API calls used here.
2. In `_box_mean`, the optional torch branch is removed. The existing NumPy/SciPy
   `uniform_filter` branch is unchanged.

`__init__.py`, local module introduction, this provenance and NOTICE are DORaM additions.
No threshold, window, boundary, training-cell-count or detection mathematics is changed.
The full pipeline, pretrained models and dataset are not included.
No upstream code from ami-yabre/sdr-project is copied into this subset.

## Dependencies and use

Dependencies: NumPy >= 2.0, SciPy (ndimage.uniform_filter, optimize.brentq,
special.gammaln). No torch, array-api-compat, CUDA, ray tracer or SDR driver is
required by this CPU-only extraction. Dependency licenses remain supplied by their
installed distributions; this directory does not redistribute them.

```python
import numpy as np
from packages.shared.vendor.aerial_isac_cfar import ca_cfar, ca_cfar_threshold_factor
factor = ca_cfar_threshold_factor([2], [16], pfa=1e-3, n_integrated=1)
mask, noise = ca_cfar(linear_power_spectrum, guard_cells=2, training_cells=16,
                      wrap=False, threshold_factor=factor)
threshold = factor * noise
```

The caller must validate finite nonnegative real input. `wrap=False` masks out
`guard + training` cells at both edges (no detection, background returned as zero).
Zero training cells, negative/fractional cell counts, invalid Pfa and overlapping
wrapped windows are rejected by the upstream validation. Scalars broadcast per axis.

`pfa` is a requested per-cell false-alarm probability under the assumed independent
exponential/Gamma background. It is not a probability that a radio, phone or person
is present. Windowed/correlated FFT bins, averaged periodograms, colored background,
clipping and multiple nearby signals can invalidate that model; measure empirical
false alarms. `n_integrated` counts independent summed powers, not arbitrarily
correlated/overlapping FFT frames. Broad transmissions can contaminate training
cells and hide their interiors; CFAR candidate cells are not a complete bandwidth
segmentation algorithm. Do not infer meters or classify Wi-Fi/Bluetooth from CFAR.
