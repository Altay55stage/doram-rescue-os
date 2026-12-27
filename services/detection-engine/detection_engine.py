"""Three temporal detectors with controlled synthetic ground truth, no RF access."""
from __future__ import annotations
import math
import time
import tracemalloc
import numpy as np

METHODS = ('calibrated_energy', 'adaptive_noise', 'robust_temporal')


def detect_windows(power_db, noise_reference_db=-90.0):
    """Detect active windows on a log-power sequence with independent thresholds.

    Fixed detector requires a separately measured noise calibration. The adaptive
    and robust detectors use only prior windows; first eight are calibration-only.
    Inputs are window powers, not decoded Wi-Fi/BLE events or devices.
    """
    power = np.asarray(power_db,dtype=float)
    if power.ndim != 1 or len(power)<9 or len(power)>100000 or not np.isfinite(power).all():
        raise ValueError('9..100000 finite scalar log-power windows required')
    if not isinstance(noise_reference_db,(int,float)) or not math.isfinite(noise_reference_db):
        raise ValueError('finite calibrated noise reference required')
    fixed = power > noise_reference_db+8
    adaptive, robust = np.zeros(len(power),dtype=bool),np.zeros(len(power),dtype=bool)
    for i in range(8,len(power)):
        previous = power[max(0,i-32):i]
        noise = float(np.percentile(previous,30))
        adaptive[i] = power[i] > noise+6
        median = float(np.median(previous))
        sigma = max(1.0,1.4826*float(np.median(np.abs(previous-median))))
        # A two-window confirmation suppresses isolated impulse interference.
        robust[i] = power[i]>median+max(4.5,3*sigma) and power[i-1]>median+max(4.5,3*sigma)
    fixed[:8] = False
    return dict(zip(METHODS,(fixed,adaptive,robust)))


def benchmark(seed=20261105,trials=20):
    """Compare window classification on identical intermittent synthetic streams.

    Truth labels refer to an injected test tone's active windows. Impulse RF
    interference remains a negative window: any alarm is therefore a false
    attribution on this benchmark, not a verified protocol-identification score.
    CPU, wall latency and peak traced Python allocations are measured separately
    per method; allocations do not equal process RSS or include all native memory.
    """
    if isinstance(seed,bool) or not isinstance(seed,int) or not 0<=seed<2**63:
        raise ValueError('seed must be an integer in [0, 2**63)')
    if isinstance(trials,bool) or not isinstance(trials,int) or not 1<=trials<=200:
        raise ValueError('trials must be integer from 1 to 200')
    rng=np.random.default_rng(seed)
    streams=[]
    for i in range(trials):
        n=128
        t=np.arange(n)
        noise=-90+2.5*np.sin(t/37)+rng.normal(0,1.2,n)
        truth=np.zeros(n,dtype=bool)
        # Long silent intervals, short bursts and a late intermittent series.
        strength=float((5,9,14)[i%3])
        for start,length in ((20,5),(48,8),(80,3),(104,6)):
            truth[start:start+length]=True
        data=noise+truth*strength
        interference=np.zeros(n,dtype=bool)
        interference[[13,38,72,99,121]]=True
        data[interference]+=rng.uniform(9,17,int(interference.sum()))
        streams.append((data,truth,interference,strength))
    metrics=[]
    # Benchmark algorithm invocations independently: avoid crediting identical
    # combined runtime to all detectors.
    for method in METHODS:
        counts={'tp':0,'fp':0,'fn':0,'tn':0}
        condition_counts={}
        wall_start=time.perf_counter(); cpu_start=time.process_time()
        already_tracing=tracemalloc.is_tracing()
        if not already_tracing:
            tracemalloc.start()
        else:
            tracemalloc.reset_peak()
        onset_latencies=[]
        for data,truth,interference,strength in streams:
            # Execute the selected detector's algorithm only.
            if method=='calibrated_energy':
                pred=data>-82; pred[:8]=False
            else:
                pred=np.zeros(len(data),dtype=bool)
                for i in range(8,len(data)):
                    prev=data[max(0,i-32):i]
                    if method=='adaptive_noise':
                        pred[i]=data[i]>np.percentile(prev,30)+6
                    else:
                        median=float(np.median(prev)); sigma=max(1.,1.4826*float(np.median(np.abs(prev-median))))
                        threshold=median+max(4.5,3*sigma)
                        pred[i]=data[i]>threshold and data[i-1]>threshold
            valid=np.arange(len(data))>=8
            tp=int(np.sum(pred & truth & valid)); fp=int(np.sum(pred & ~truth & valid))
            fn=int(np.sum(~pred & truth & valid)); tn=int(np.sum(~pred & ~truth & valid))
            for key,value in zip(('tp','fp','fn','tn'),(tp,fp,fn,tn)):
                counts[key]+=value
            cc=condition_counts.setdefault(str(strength),{'tp':0,'fp':0,'fn':0,'tn':0,'interference_alarms':0,'interference_windows':0})
            for key,value in zip(('tp','fp','fn','tn'),(tp,fp,fn,tn)):
                cc[key]+=value
            cc['interference_alarms']+=int(np.sum(pred & interference));cc['interference_windows']+=int(interference.sum())
            for onset in (20,48,80,104):
                end=onset
                while end<len(truth) and truth[end]:end+=1
                hits=np.flatnonzero(pred[onset:end])
                if len(hits):onset_latencies.append(int(hits[0]))
        _,peak=tracemalloc.get_traced_memory()
        if not already_tracing:tracemalloc.stop()
        cpu=time.process_time()-cpu_start; wall=time.perf_counter()-wall_start
        tp,fp,fn,tn=[counts[k] for k in ('tp','fp','fn','tn')]
        metrics.append({'method':method,**counts,'true_positive':tp,'false_positive':fp,'false_negative':fn,
                        'precision':tp/(tp+fp) if tp+fp else None,
                        'recall':tp/(tp+fn) if tp+fn else None,
                        'false_positive_rate':fp/(fp+tn) if fp+tn else None,
                        'detection_rate':tp/(tp+fn) if tp+fn else None,
                        'missed_bursts':trials*4-len(onset_latencies),
                        'mean_detected_onset_latency_windows':float(np.mean(onset_latencies)) if onset_latencies else None,
                        'cpu_s':cpu,'wall_s':wall,'latency_ms_per_stream':wall*1000/trials,
                        'peak_traced_python_bytes':peak,'conditions':condition_counts})
    return {'mode':'SIMULATED','seed':seed,'trials':trials,'window_count_per_trial':128,
            'truth':'injected intermittent test-source windows; impulse interference is negative',
            'methods':metrics,'winner':None,
            'limits':['Synthetic benchmark only; no smartphone or protocol detection validation.',
                      'Latency in windows requires a chosen sample-window duration to express seconds.',
                      'No automatic winner: compare missed events, false alarms and interference sensitivity.',
                      'Memory is traced Python allocations, not native NumPy memory or total RSS.']}


def analyze_spectrum(analysis, center_hz=None, rate_sps=None):
    """Apply legacy spectral heuristics to one recorded mean spectrum.

    Adjacent flagged bins become energy candidates. No labels or truth are
    available for a measured spectrum, so precision/recall cannot be computed.
    Optional center/rate exclude the central 2% and outer 6% of the sampled band.
    These spectral heuristics differ from the temporal synthetic benchmark.
    """
    if not isinstance(analysis,dict):
        raise ValueError('analysis must be an object with frequency_hz and power_db arrays')
    frequencies=np.asarray(analysis.get('frequency_hz',[]),dtype=float)
    power=np.asarray(analysis.get('power_db',[]),dtype=float)
    if frequencies.ndim!=1 or power.ndim!=1 or not 16<=len(power)<=8192 or len(frequencies)!=len(power):
        raise ValueError('16..8192 matching scalar spectrum bins required')
    if not np.isfinite(frequencies).all() or not np.isfinite(power).all():
        raise ValueError('finite frequency and power bins required')
    if np.any(frequencies <= 0) or np.any(frequencies > 1e12) or np.any(np.abs(power) > 1000):
        raise ValueError('frequency or relative-dB bins outside supported physical bounds')
    spacing=np.diff(frequencies)
    if not np.all(spacing>0):
        raise ValueError('strictly increasing frequency bins required')
    bin_width=float(np.median(spacing))
    if not np.allclose(spacing,bin_width,rtol=1e-5,atol=1e-5):
        raise ValueError('uniform frequency spacing required for spectral-bin consolidation')
    eligible=np.ones(len(power),dtype=bool)
    exclusions='UNAVAILABLE_WITHOUT_CENTER_AND_RATE'
    if center_hz is not None or rate_sps is not None:
        if (isinstance(center_hz,bool) or isinstance(rate_sps,bool)
                or not isinstance(center_hz,(int,float)) or not isinstance(rate_sps,(int,float))
                or not math.isfinite(center_hz) or not math.isfinite(rate_sps)
                or center_hz<=0 or rate_sps<=0):
            raise ValueError('positive finite center_hz and rate_sps required together')
        offsets=np.abs(frequencies-center_hz)
        eligible=(offsets>.02*rate_sps)&(offsets<.44*rate_sps)
        exclusions='DC_2_PERCENT_AND_OUTER_6_PERCENT_EXCLUDED'
    # Existing receive-only prototype utility is the canonical implementation.
    # The import does not construct or initialize an SDR.
    from pathlib import Path
    import sys
    legacy=str(Path(__file__).resolve().parents[2]/'application'/'src')
    if legacy not in sys.path:
        sys.path.insert(0,legacy)
    from doram import detect_three
    masks,local,floor=detect_three(power)
    methods=[]
    for method,mask in masks.items():
        indices=np.flatnonzero(mask & eligible)
        groups=np.split(indices,np.flatnonzero(np.diff(indices)>1)+1) if len(indices) else []
        events=[]
        for group in groups:
            peak=int(group[np.argmax(power[group])])
            events.append({'frequency_hz':float(frequencies[peak]),
                           'power_db':float(power[peak]),'noise_db':float(local[peak]),
                           'bandwidth_hz':len(group)*bin_width,
                           'first_bin_hz':float(frequencies[group[0]]),
                           'last_bin_hz':float(frequencies[group[-1]]),
                           'kind':'UNATTRIBUTED_ENERGY_CANDIDATE'})
        methods.append({'method':method,'flagged_bins':int(len(indices)),
                        'event_count':len(events),'events':events})
    mode=analysis.get('mode','UNKNOWN')
    if mode not in ('REAL','SIMULATED','UNKNOWN'):
        mode='UNKNOWN'
    return {'status':'ESTIMATED','mode':mode,'provenance':mode,'calibration':'UNKNOWN',
            'methods':methods,'noise_median_db':float(floor),
            'eligible_bins':int(eligible.sum()),'exclusions':exclusions,
            'precision':None,'recall':None,
            'limits':['Unlabelled RF spectrum: no ground truth for precision or recall.',
                      'Candidate energy does not identify a phone, person, protocol or unique emitter.',
                      'Adjacent FFT bins are consolidated; event bandwidth is spectral-bin extent, not protocol bandwidth.',
                      'Mean spectra cannot establish event duration or intermittent-event detection performance.']}
