#
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#

# Modified by DORaM: extracted CA-CFAR helpers only; NumPy CPU specialization.
# Upstream revision: c8c4f2ceadddccd744165030de7ed379a9ad0db8
# See PROVENANCE.md for exact extraction and changes. No detector mathematics changed.
"""CPU CA-CFAR subset from NVIDIA Aerial ISAC SDK (Apache-2.0).

Input must be finite real nonnegative linear power. Outputs are spectral
candidates and a local background estimate, never device/person identities.
NumPy >= 2.0 and SciPy are required. No radio, GPU or model is initialized.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
import numpy as np
import numpy.typing as npt
from scipy.ndimage import uniform_filter
from scipy.optimize import brentq
from scipy.special import gammaln

IntOrTuple = int | Sequence[int]
BoolOrTuple = bool | Sequence[bool]

def _broadcast_per_axis(value, ndim: int, name: str, dtype) -> np.ndarray:
    """Broadcast a per-axis argument to shape (ndim,), numpy-style.

    Delegates to ``np.broadcast_to`` so any ``value`` whose shape broadcasts
    against ``(ndim,)`` is accepted (a bare scalar, a length-1 sequence, a
    length-``ndim`` sequence, ...); anything else raises.
    """
    try:
        out = np.broadcast_to(np.asarray(value, dtype=dtype), (ndim,))
    except ValueError as exc:
        raise ValueError(
            f"{name} (shape {np.shape(value)}) does not broadcast "
            f"against spectrum.ndim={ndim}"
        ) from exc
    return out



def _pfa_at_factor(factor: float, n_training: int, n_integrated: int) -> float:
    """Realized Pfa for a threshold multiplier, with ``n_integrated`` folded in.

    Cell under test and training cells are all Gamma(``n_integrated``) in the
    same unknown noise scale, which cancels in the ratio, so this depends only
    on the counts. Written in logs because ``n_training * n_integrated`` reaches
    the hundreds and the factorials overflow well before that.
    """
    c = factor / n_training
    m = n_training * n_integrated
    k = np.arange(n_integrated)
    log_terms = (
        gammaln(m + k) - gammaln(m) - gammaln(k + 1) + k * np.log(c / (1.0 + c))
    )
    return float(np.exp(-m * np.log1p(c) + log_terms).sum())



def _training_count(guard_cells, training_cells) -> int:
    """Training cells in one window geometry, validated; see
    :func:`ca_cfar_threshold_factor` for what each check guards against."""
    guard = np.atleast_1d(np.asarray(guard_cells))
    train = np.atleast_1d(np.asarray(training_cells))
    if guard.shape != train.shape:
        raise ValueError(
            f"guard_cells (shape {guard.shape}) and training_cells (shape "
            f"{train.shape}) must describe the same number of axes"
        )

    for name, values in (("guard_cells", guard), ("training_cells", train)):
        integral = values.astype(int)
        # Cell counts must be whole numbers; a fractional value (e.g. from
        # an unintended `/` instead of `//` upstream) would otherwise be
        # silently truncated by the cast rather than surfaced as an error.
        if not np.all(np.equal(values, integral)):
            raise ValueError(
                f"{name} must be integer-valued on every axis, got {values}"
            )
        # Negative counts are meaningless as window half-widths: a negative
        # guard yields a negative guard volume, which *inflates* N instead
        # of shrinking it, so the N <= 0 guard below would let it through.
        if np.any(integral < 0):
            raise ValueError(
                f"{name} must be non-negative on every axis, got "
                f"{tuple(int(v) for v in integral)}"
            )

    guard = guard.astype(int)
    train = train.astype(int)
    full_size = tuple(2 * (g + t) + 1 for g, t in zip(guard, train, strict=True))
    guard_size = tuple(2 * g + 1 for g in guard)
    n_training = int(np.prod(full_size)) - int(np.prod(guard_size))

    # No training cells leaves nothing to estimate the noise floor from.
    # Falling back to a zero threshold here would flag every positive cell
    # as a detection, so reject it instead.
    if n_training <= 0:
        raise ValueError(
            f"the guard+training window {full_size} encloses no training cells "
            f"beyond the guard window {guard_size} (N={n_training}); "
            f"training_cells must be at least 1 on some axis"
        )

    return n_training



def ca_cfar_threshold_factor(
    guard_cells: Sequence[int],
    training_cells: Sequence[int],
    pfa: float,
    n_integrated: int = 1,
) -> float:
    """CA-CFAR threshold multiplier for one guard/training window geometry.

    The threshold at a cell is this factor times the mean of that cell's
    training cells, so a caller holding one of the two can recover the
    other: ``threshold = factor * noise_estimate``. :func:`ca_cfar` uses
    this for its own threshold, which is what keeps the relation below
    stated once.

    Parameters
    ----------
    guard_cells, training_cells : array_like of int
        Cells per side, **per axis**. Unlike :func:`ca_cfar`'s arguments
        these are not broadcast against a spectrum -- there is no spectrum
        here to broadcast against -- so their common length *is* the number
        of dimensions, and a scalar describes a 1-D spectrum.
    pfa : float
        Probability of false alarm, strictly between 0 and 1.
    n_integrated : int, default 1
        Number of independent power samples summed into each cell of the
        spectrum before detection -- the antenna count, when a range-Doppler
        cube is reduced by summing ``|RD|^2`` over receive antennas. The
        default describes a single-channel power map.

    Returns
    -------
    float
        The multiplier ``T``. Dimensionless, and independent of the
        spectrum's scale.

    Raises
    ------
    ValueError
        If ``pfa`` does not lie strictly between 0 and 1; if ``guard_cells``
        or ``training_cells`` is not a non-negative whole number on every
        axis; if the two do not describe the same number of axes; if the
        geometry encloses no training cells; or if ``n_integrated`` is not a
        whole number of at least 1.

    Notes
    -----
    For an exponentially-distributed (Rayleigh-power) background the
    cell-averaging estimate of the noise is chi-squared with ``2N`` degrees
    of freedom, giving ``Pfa = (1 + T/N)^-N`` with ``N`` the total
    training-cell count. Solved for the multiplier that realizes a
    requested ``Pfa``::

        T = N * (Pfa^(-1/N) - 1)

    ``N`` is the guard+training window volume less the guard+CUT window
    volume, since the training cells are what lies between the two.

    Summing ``A = n_integrated`` independent power samples into each cell
    makes the background Gamma(``A``) rather than exponential, so that
    relation no longer holds: the cell under test is Gamma(``A``) and the
    training sum Gamma(``N*A``), and their ratio gives::

        Pfa = (1 + c)^(-N*A) * sum_{k<A} C(N*A + k - 1, k) * (c/(1+c))^k

    with ``c = T/N``. At ``A = 1`` the sum has a single unit term and this
    collapses to the closed form above, which is what the ``A = 1`` branch
    returns -- exactly, without a root find. Above it there is no closed
    form, so the relation is inverted numerically.

    Integration concentrates the background, so the multiplier a given
    ``Pfa`` needs *falls* as ``A`` grows. Using the ``A = 1`` form on a
    combined map therefore thresholds far too high rather than too low: at
    ``N = 248`` and ``Pfa = 1e-6``, four antennas want ``T = 5.39`` where
    the exponential form gives ``14.21``, so the detector runs 4.2 dB less
    sensitive than asked and its realized ``Pfa`` is ``2.7e-20``. The error
    is one of sensitivity, not of false alarms.
    """
    # NaN fails this comparison too, which is the intent: the closed-form
    # threshold below is only defined for a probability in (0, 1).
    if not 0.0 < pfa < 1.0:
        raise ValueError(f"pfa must lie strictly between 0 and 1, got {pfa}")

    # A whole number, and at least one sample: the Gamma shape below is a
    # sample count, and a fractional or zero one describes no detector.
    if n_integrated != int(n_integrated) or int(n_integrated) < 1:
        raise ValueError(
            f"n_integrated must be a whole number of at least 1, got {n_integrated}"
        )
    n_integrated = int(n_integrated)

    n_training = _training_count(guard_cells, training_cells)

    exponential = float(n_training * (pfa ** (-1 / n_training) - 1))
    if n_integrated == 1:
        return exponential

    # Integration only lowers the multiplier, so the exponential value brackets
    # the root from above; Pfa -> 1 as the multiplier -> 0 brackets it from
    # below for any pfa < 1. The root is therefore always enclosed.
    return float(
        brentq(
            lambda t: _pfa_at_factor(t, n_training, n_integrated) - pfa,
            1e-12,
            exponential,
            xtol=1e-12,
            rtol=1e-14,
        )
    )



@dataclass(frozen=True)
class _CfarWindow:
    """A CFAR window geometry, validated against one spectrum."""

    xp: Any
    """The spectrum's array namespace, from :func:`aerial_isac.sensing._backend.array_namespace`."""
    spectrum: Any
    """The spectrum, an array of ``xp`` in the dtype it was given in."""
    guard: np.ndarray
    """Guard cells per side, per axis."""
    train: np.ndarray
    """Training cells per side beyond the guard, per axis."""
    wraps: np.ndarray
    """Per-axis cyclic flag."""
    margins: np.ndarray
    """``guard + train`` per axis: the window's half-width."""
    full_size: tuple[int, ...]
    """The guard+training window's size per axis."""
    guard_size: tuple[int, ...]
    """The guard+CUT window's size per axis."""
    n_training: int
    """Training cells per window: the full window less the guard+CUT window."""
    filter_mode: tuple[str, ...]
    """:func:`scipy.ndimage.uniform_filter` mode per axis."""
    valid: Any
    """Cells with a whole training window, a boolean array of ``xp``: every
    cell along a wrapped axis."""



def _cfar_window(spectrum, guard_cells, training_cells, wrap, threshold_factor) -> _CfarWindow:
    """Validate a CFAR call's arguments and resolve its window geometry.

    Shared by :func:`ca_cfar` and :func:`os_cfar`, which differ only in how
    they summarise the training cells; see :func:`ca_cfar` for what each
    check guards against.
    """
    # NaN fails this comparison too, which is the intent: a threshold is a
    # positive multiple of the local mean, and a NaN one would flag nothing at
    # all rather than raise.
    if not 0.0 < threshold_factor < np.inf:
        raise ValueError(
            f"threshold_factor must be finite and positive, got {threshold_factor}"
        )

    xp, like = np, {"device": "cpu"}  # DORaM: NumPy-only specialization.
    spectrum = xp.asarray(spectrum)
    ndim = spectrum.ndim

    guard = _broadcast_per_axis(guard_cells, ndim, "guard_cells", int)
    train = _broadcast_per_axis(training_cells, ndim, "training_cells", int)
    wraps = _broadcast_per_axis(wrap, ndim, "wrap", bool)

    for name, raw, values in (
        ("guard_cells", guard_cells, guard),
        ("training_cells", training_cells, train),
    ):
        # Cell counts must be whole numbers; a fractional value (e.g. from an
        # unintended `/` instead of `//` upstream) would otherwise be
        # silently truncated by the cast to int above rather than surfaced
        # as an error.
        if not np.all(np.equal(raw, values)):
            raise ValueError(f"{name} must be integer-valued on every axis, got {raw}")

        # Negative counts are meaningless as window half-widths and would not
        # be caught downstream: a negative `guard_cells` yields a negative
        # guard volume, which *inflates* N instead of shrinking it, so the
        # N <= 0 guard below lets it through and only `uniform_filter`
        # complains, obscurely.
        if np.any(values < 0):
            raise ValueError(
                f"{name} must be non-negative on every axis, got "
                f"{tuple(int(v) for v in values)}"
            )

    margins = guard + train

    # A cyclic window wider than its axis would wrap onto itself, counting
    # cells more than once: the effective training-cell count would then be
    # below the nominal `N` the threshold factor is derived from, silently
    # shifting the realized Pfa. Reject it rather than return wrong numbers.
    for axis, (m, w) in enumerate(zip(margins, wraps, strict=True)):
        if w and 2 * m + 1 > spectrum.shape[axis]:
            raise ValueError(
                f"wrapped axis {axis} has length {spectrum.shape[axis]}, but the "
                f"training window needs at least {2 * m + 1} samples "
                f"(2 * (guard_cells + training_cells) + 1); the cyclic window "
                f"would overlap itself and the effective Pfa would not match "
                f"the requested one"
            )

    full_size = tuple(2 * m + 1 for m in margins)
    guard_size = tuple(2 * g + 1 for g in guard)
    full_volume = int(np.prod(full_size))
    guard_volume = int(np.prod(guard_size))
    N = full_volume - guard_volume

    # No training cells (e.g. training_cells=0 on every axis) leaves nothing
    # to estimate the noise floor from. Falling back to a zero threshold here
    # would flag every positive cell as a detection, so reject it instead.
    if N <= 0:
        raise ValueError(
            f"the guard+training window {full_size} encloses no training cells "
            f"beyond the guard window {guard_size} (N={N}); training_cells must "
            f"be at least 1 on some axis"
        )

    # Per-axis filter mode: 'wrap' cycles the training window around that
    # axis; 'constant'/0 padding is only a placeholder for non-wrapped axes
    # since those cells get masked out below anyway.
    filter_mode = tuple("wrap" if w else "constant" for w in wraps)

    # On non-wrapped axes, the 'constant'/0 padding used above only affects
    # cells within `margins` of that axis's border, where the training
    # window would otherwise spill outside the array. Mask those out,
    # matching the nested-loop reference which never evaluates them.
    # Wrapped axes need no masking since the window is well-defined
    # (cyclically) everywhere.
    valid = xp.ones(spectrum.shape, dtype=xp.bool, device=like["device"])
    for axis, (m, w) in enumerate(zip(margins, wraps, strict=True)):
        if m <= 0 or w:
            continue
        lo = [slice(None)] * ndim
        lo[axis] = slice(0, m)
        valid[tuple(lo)] = False
        hi = [slice(None)] * ndim
        hi[axis] = slice(spectrum.shape[axis] - m, spectrum.shape[axis])
        valid[tuple(hi)] = False

    return _CfarWindow(
        xp=xp,
        spectrum=spectrum,
        guard=guard,
        train=train,
        wraps=wraps,
        margins=margins,
        full_size=full_size,
        guard_size=guard_size,
        n_training=N,
        filter_mode=filter_mode,
        valid=valid,
    )



def ca_cfar(
    spectrum: npt.ArrayLike,
    guard_cells: IntOrTuple = 2,
    training_cells: IntOrTuple = 4,
    wrap: BoolOrTuple = False,
    *,
    threshold_factor: float,
    dtype=None,
):
    """N-dimensional Cell-Averaging CFAR (Constant False Alarm Rate) detector.

    CFAR provides adaptive thresholding based on local noise/clutter statistics.
    It does not suppress clutter but detects targets above the local noise floor.

    Parameters
    ----------
    spectrum : array_like or torch.Tensor
        Real-valued power/magnitude spectrum, any number of dimensions
        (e.g. [num_doppler, num_range] or [num_doppler, num_range, num_angle]).
        A tensor is detected in torch, on its device; anything else as a
        numpy array.
    guard_cells : int or array_like of int
        Number of guard cells per side, per axis. Broadcast against
        ``(spectrum.ndim,)`` the usual numpy way, so a scalar applies to
        every axis and a length-``spectrum.ndim`` sequence sets it per axis.
    training_cells : int or array_like of int
        Number of training cells per side, per axis. Broadcast the same way
        as ``guard_cells``.
    wrap : bool or array_like of bool
        Border handling per axis, broadcast the same way as ``guard_cells``.
        ``False`` (default, every axis) leaves cells within a margin of
        ``guard_cells + training_cells`` of that axis's edges unevaluated,
        with no detection and a zero noise estimate. ``True`` treats the
        axis as cyclic (e.g. a periodic Doppler or angle axis) so the
        training window wraps around instead of being dropped, and every
        cell along that axis gets a real detection/threshold. A wrapped
        axis must be at least ``2 * (guard_cells + training_cells) + 1``
        samples long, otherwise the cyclic window would overlap itself.
    threshold_factor : float
        Multiplier on the local training-cell mean. Keyword-only and required;
        :func:`ca_cfar_threshold_factor` derives it. See Examples.
    dtype : dtype, optional
        What the training sums, and so the noise estimate, are computed in:
        float64 of the spectrum's kind when omitted, whatever the spectrum's
        own dtype. A training sum is the difference of two box sums, so it
        loses about the dtype's epsilon times the strongest cell in the
        window: in float32, 2e-2 of the noise estimate beside a return 80 dB
        above it, and all of it some 20 dB further. Narrower is faster where
        the dynamic range allows it.

    Returns
    -------
    detections : np.ndarray or torch.Tensor
        Boolean detection map, same shape as ``spectrum``. Cells too close
        to a non-wrapped axis's border for a full training window are never
        flagged; wrapped axes have no such gap.
    noise_estimate : np.ndarray or torch.Tensor
        Local noise estimate at each cell: the mean of its training cells, in
        the units of ``spectrum`` (0 in the unevaluated non-wrapped border
        region, if any).

    Raises
    ------
    ValueError
        If ``guard_cells``, ``training_cells`` or ``wrap`` does not broadcast
        against ``(spectrum.ndim,)``; if ``threshold_factor`` is not finite
        and positive; if ``guard_cells`` or ``training_cells`` is negative on
        any axis; if ``training_cells`` leaves no training cells outside the
        guard window; or if a wrapped axis is shorter than
        ``2 * (guard_cells + training_cells) + 1`` samples.

    Notes
    -----
    This is the CA-CFAR (Cell-Averaging) flavour: the noise estimate at each
    cell under test is the arithmetic mean of *all* surrounding training
    cells (no leading/lagging split, no greatest-of/smallest-of clutter-edge
    logic, no order-statistic/OS-CFAR percentile). What the multiplier
    should be does not belong here: for a CA-CFAR threshold on a
    Gamma-distributed background :func:`ca_cfar_threshold_factor` derives it
    from a requested ``pfa``, and a different background or a different
    flavour is a different factor rather than a different detector. The
    threshold map, if wanted, is ``threshold_factor`` times
    ``noise_estimate``. CA-CFAR is optimal for homogeneous background but
    degrades near clutter edges or with multiple closely-spaced targets in the
    training window.

    Examples
    --------
    Derive the multiplier from the same window geometry the detector is given.
    Nothing checks that the two agree, and the multiplier depends on the
    training-cell count:

    >>> import numpy as np
    >>> from aerial_isac.sensing.peak import ca_cfar, ca_cfar_threshold_factor
    >>> power_map = np.random.default_rng(0).exponential(size=(64, 64))
    >>> guard, training = (2, 2), (4, 8)
    >>> factor = ca_cfar_threshold_factor(guard, training, pfa=1e-4)
    >>> detections, noise_map = ca_cfar(
    ...     power_map, guard_cells=guard, training_cells=training,
    ...     wrap=True, threshold_factor=factor,
    ... )

    ``noise_map`` is the local noise estimate an SNR is measured against, and
    the same factor times it is the threshold each cell was compared with:

    >>> threshold_map = factor * noise_map

    A map formed by summing ``|RD|^2`` over four receive antennas has a
    Gamma(4) background rather than an exponential one, which the multiplier
    has to be told; left at the default it lands 4.2 dB high:

    >>> factor = ca_cfar_threshold_factor(guard, training, pfa=1e-4, n_integrated=4)
    """
    window = _cfar_window(spectrum, guard_cells, training_cells, wrap, threshold_factor)
    xp, spectrum = window.xp, window.spectrum
    full_size, guard_size = window.full_size, window.guard_size
    full_volume, guard_volume = int(np.prod(full_size)), int(np.prod(guard_size))
    N = window.n_training
    threshold_factor = float(threshold_factor)
    summed = xp.astype(spectrum, xp.float64 if dtype is None else dtype)

    # Training-cell sum = (full guard+training window sum) - (inner guard+CUT window sum),
    # both obtained as box-filter means scaled back up to sums.
    full_sum = _box_mean(summed, full_size, window.wraps) * full_volume
    guard_sum = _box_mean(summed, guard_size, window.wraps) * guard_volume
    training_sum = full_sum - guard_sum
    noise_estimate = training_sum / N

    detections = threshold_factor * noise_estimate < spectrum

    valid = window.valid
    detections &= valid
    noise_estimate = xp.where(valid, noise_estimate, 0.0)

    return detections, noise_estimate



def _box_mean(spectrum, size: tuple[int, ...], wraps):
    """Mean over an odd-sized box centred on each cell, cyclic along ``wraps``
    and zero-filled along the other axes."""
    mode = tuple("wrap" if w else "constant" for w in wraps)
    return uniform_filter(spectrum, size=size, mode=mode, cval=0.0)

