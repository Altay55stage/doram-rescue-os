"""Bounded, receive-only analysis of weak narrowband energy and brief bursts.

Power is relative to digital full scale. Local noise ratios are estimates, not
calibrated RF SNR. No spectral event establishes a protocol or device identity.
DC removal affects a private analysis copy; caller I/Q is never modified.
"""
from __future__ import annotations
import math
import numpy as np


class WeakSignalDetector:
    def __init__(self, nfft=1024, mode='REAL', max_candidates=12):
        if type(nfft) is not int or nfft < 256 or nfft > 4096 or nfft & (nfft-1):
            raise ValueError('nfft must be power of two from 256 to 4096')
        if mode not in ('REAL', 'SIMULATED', 'UNKNOWN'):
            raise ValueError('explicit provenance required')
        if type(max_candidates) is not int or not 1 <= max_candidates <= 32:
            raise ValueError('max_candidates must be from 1 to 32')
        self.nfft, self.mode, self.max_candidates = nfft, mode, max_candidates
        self.window = np.hanning(nfft).astype(np.float32)
        self.norm = float(self.window.sum()**2)
        self._config = None
        self._reset()

    def _reset(self):
        self._tail = np.empty(0, np.complex64)
        self._integrated = None
        self._baseline = None
        self._active = np.zeros(self.nfft, dtype=bool)
        self._hits = np.zeros(self.nfft, dtype=np.int16)
        self._calls = 0

    def mark_discontinuity(self):
        """Never join FFT samples or consecutive-hit evidence across unobserved gaps."""
        self._tail = np.empty(0, np.complex64)
        self._hits.fill(0)
        self._active.fill(False)

    def _noise(self, power):
        # Ordered-statistic CFAR: 24 training bins per side, 4 guard bins.
        # Edges are excluded later, so circular training is never used there.
        training = np.stack([np.roll(power, shift) for shift in
                             tuple(range(5,29)) + tuple(range(-28,-4))])
        return np.maximum(np.median(training, axis=0), 1e-20)

    def process(self, samples, center_hz, sample_rate_sps, gain_db):
        for name, value in (('center_hz',center_hz), ('sample_rate_sps',sample_rate_sps), ('gain_db',gain_db)):
            if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value):
                raise ValueError(name+' must be finite')
        if center_hz <= 0 or sample_rate_sps <= 0 or not 0 <= gain_db <= 100:
            raise ValueError('positive frequency/rate and gain in [0,100] required')
        chunk = np.asarray(samples)
        if chunk.ndim != 1 or chunk.dtype.kind != 'c' or len(chunk) > 1_048_576 or not np.isfinite(chunk).all():
            raise ValueError('one-dimensional finite complex IQ, at most 1048576 samples required')
        config = (float(center_hz), float(sample_rate_sps), float(gain_db))
        reset = config != self._config
        if reset:
            self._reset()
            self._config = config
        n = len(chunk)
        quality = {'samples':n,
                   'near_fullscale_fraction':float(np.mean((np.abs(chunk.real)>=.95)|(np.abs(chunk.imag)>=.95))) if n else None,
                   'rms':float(np.sqrt(np.mean(np.abs(chunk.astype(np.complex128))**2))) if n else None,
                   'dc_removed_for_analysis_only':True, 'raw_iq_modified':False}
        # Only one bounded input and up to 32 frames are converted at a time.
        data = np.concatenate((self._tail, chunk))
        frame_count = len(data)//self.nfft
        self._tail = data[frame_count*self.nfft:].astype(np.complex64, copy=True)
        base = {'mode':self.mode, 'attribution':'NOT_ESTABLISHED', 'distance_m':None,
                'device_type':'UNKNOWN', 'quality':quality,
                'configuration_reset':reset, 'fft_frames':frame_count,
                'retained_tail_samples':len(self._tail),
                'units':'relative dBFS per FFT bin; local noise excess is estimated, not calibrated RF SNR',
                'methods':['analysis-only DC removal', 'Hann-window Welch mean',
                           'local median CFAR (48 training / 8 guard bins)',
                           'short-window burst maximum', 'noncoherent temporal integration and hysteresis'],
                'limits':['Energy events are not devices, people or protocol identifications.',
                          'A lower threshold trades sensitivity against false alarms; no completeness guarantee.',
                          'Median CFAR may miss broadband or crowded spectra; lack of candidates is not lack of RF.',
                          'Temporal state resets on frequency, sample-rate or gain change.']}
        if not frame_count:
            return dict(base,status='BUFFERING',frequency_hz=[],power_db=[],noise_db=None,candidates=[])
        total = np.zeros(self.nfft, np.float64)
        peak = np.zeros(self.nfft, np.float64)
        for start in range(0, frame_count, 32):
            frames = data[start*self.nfft:min(start+32,frame_count)*self.nfft].reshape(-1,self.nfft).astype(np.complex64,copy=True)
            frames -= frames.mean(axis=1,keepdims=True)
            fft = np.fft.fftshift(np.fft.fft(frames*self.window,axis=1),axes=1)
            power = np.abs(fft)**2/self.norm
            total += power.sum(axis=0)
            peak = np.maximum(peak,power.max(axis=0))
        mean = total/frame_count
        local = self._noise(mean)
        self._calls += 1
        self._integrated = mean.copy() if self._integrated is None else .75*self._integrated+.25*mean
        self._baseline = local.copy() if self._baseline is None else .9*self._baseline+.1*local
        # Use current local floor as well as history: a new broadband noise rise
        # must not be reinterpreted as many weak narrowband transmitters.
        floor = np.maximum(local, self._baseline)
        ratio = 10*np.log10(np.maximum(mean,1e-20)/floor)
        integrated_ratio = 10*np.log10(np.maximum(self._integrated,1e-20)/floor)
        burst_ratio = 10*np.log10(np.maximum(peak,1e-20)/floor)
        offsets = np.fft.fftshift(np.fft.fftfreq(self.nfft,1/sample_rate_sps))
        eligible = (np.abs(offsets)>.02*sample_rate_sps)&(np.abs(offsets)<.44*sample_rate_sps)
        above = eligible & (ratio>=4.5)
        self._hits = np.where(above,np.minimum(self._hits+1,1000),np.maximum(self._hits-1,0)).astype(np.int16)
        persistent = eligible & (self._hits>=2) & (integrated_ratio>=np.where(self._active,3.5,4.5))
        self._active = persistent
        average = eligible & (ratio>=6.)
        # At most ~1M samples/call means <=4096 FFTs. 16 dB limits random
        # maximum-of-many noise excursions; this threshold is not a promised Pfa.
        burst = eligible & (burst_ratio>=16.)
        flagged = average|persistent|burst
        indices = np.flatnonzero(flagged)
        groups = np.split(indices,np.flatnonzero(np.diff(indices)>2)+1) if len(indices) else []
        candidates=[]
        for group in groups:
            index=int(group[np.argmax(np.maximum(ratio[group],burst_ratio[group]-10.))])
            methods=[]
            if average[group].any():methods.append('AVERAGED_ENERGY')
            if persistent[group].any():methods.append('PERSISTENT_INTEGRATED_ENERGY')
            if burst[group].any():methods.append('BRIEF_BURST_ENERGY')
            candidates.append({'frequency_hz':float(center_hz+offsets[index]),
                               'bandwidth_hz':float((int(group[-1])-int(group[0])+1)*sample_rate_sps/self.nfft),
                               'power_relative_db':float(10*np.log10(max(mean[index],1e-20))),
                               'estimated_noise_excess_db':float(ratio[index]),
                               'burst_peak_excess_db':float(burst_ratio[index]),
                               'integrated_excess_db':float(integrated_ratio[index]),
                               'consecutive_evidence_score':int(self._hits[index]),
                               'methods':methods,'interpretation':'ENERGY_CANDIDATE_ONLY'})
        candidates.sort(key=lambda c:max(c['estimated_noise_excess_db'],c['burst_peak_excess_db']-10),reverse=True)
        db = 10*np.log10(np.maximum(mean,1e-20))
        return dict(base,status='MEASURED',frequency_hz=(center_hz+offsets).tolist(),
                    power_db=db.tolist(),noise_db=float(np.median(10*np.log10(floor[eligible]))),
                    candidates=candidates[:self.max_candidates],
                    temporal_windows=self._calls, fft_bin_width_hz=float(sample_rate_sps/self.nfft),
                    thresholds_db={'average':6.,'integrated_on':4.5,'integrated_hold':3.5,'burst':16.},
                    broadband_change_db=float(10*np.log10(max(float(np.median(local[eligible])),1e-20)/max(float(np.median(self._baseline[eligible])),1e-20))))
