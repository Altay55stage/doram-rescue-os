"""Small interpretable radio-event ML baseline. Research only, no live/TX path.

Training data here are generated tones/bursts and noise, not phone recordings.
An event score does not establish a protocol, device, person or physical range.
"""
from __future__ import annotations
import argparse
import json
import math
from pathlib import Path
import time
import numpy as np

FEATURES = ['mean_local_peak_db', 'burst_local_peak_db', 'spectral_flatness',
            'frame_power_peak_db', 'amplitude_crest_db']
NFFT = 1024
SAMPLES = 16384
LIMITS = [
    'Trained only on generated narrowband tones, brief bursts and stationary noise.',
    'Held-out synthetic results do not measure phone detection, range or field accuracy.',
    'Model score is not a calibrated probability. No live classifier is enabled.',
    'Crowded spectra, real interference, receivers and protocols require independent labelled data.',
]


def features(samples):
    """Five scale-independent summaries of finite bounded complex IQ."""
    x = np.asarray(samples)
    if x.ndim != 1 or x.dtype.kind != 'c' or not NFFT <= len(x) <= 262144 or not np.isfinite(x).all():
        raise ValueError('1024..262144 finite, one-dimensional complex IQ samples required')
    # Scale first to prevent overflow for otherwise finite very large inputs.
    scale = max(float(np.max(np.abs(x.real))), float(np.max(np.abs(x.imag))))
    if scale == 0:
        return np.zeros(len(FEATURES), np.float64)
    x = x.astype(np.complex128, copy=True)/scale
    frames = x[:len(x)//NFFT*NFFT].reshape(-1, NFFT).copy()
    frames -= frames.mean(axis=1, keepdims=True)
    power = np.abs(np.fft.fftshift(np.fft.fft(frames*np.hanning(NFFT), axis=1), axes=1))**2
    mean = power.mean(axis=0)
    local = np.median(np.stack([np.roll(mean, shift) for shift in
        tuple(range(5,29))+tuple(range(-28,-4))]), axis=0)
    valid = (np.abs(np.fft.fftshift(np.fft.fftfreq(NFFT))) > .02) & (np.abs(np.fft.fftshift(np.fft.fftfreq(NFFT))) < .44)
    floor = np.maximum(local[valid], 1e-24)
    spectrum = np.maximum(mean[valid], 1e-24)
    frame_power = np.mean(np.abs(frames)**2, axis=1)
    sample_power = np.abs(x)**2
    out = np.array([
        10*np.log10(max(float(np.max(spectrum/floor)), 1e-24)),
        10*np.log10(max(float(np.max(power[:, valid]/floor)), 1e-24)),
        float(np.exp(np.mean(np.log(spectrum)))/np.mean(spectrum)),
        10*np.log10(max(float(np.max(frame_power)/max(float(np.median(frame_power)), 1e-24)), 1e-24)),
        10*np.log10(max(float(np.max(sample_power)/max(float(np.mean(sample_power)), 1e-24)), 1e-24)),
    ])
    if not np.isfinite(out).all():
        raise ValueError('non-finite feature extraction result')
    return out


def _integer(value, name, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f'{name} must be an integer in [{low}, {high}]')
    return value


def _dataset(count, seed):
    rng = np.random.default_rng(seed)
    rows, labels, kinds = [], [], []
    t = np.arange(SAMPLES)
    for index in range(count):
        label = index % 2
        colored = (index//2) % 2 == 1
        x = (rng.normal(size=SAMPLES)+1j*rng.normal(size=SAMPLES))/np.sqrt(2)
        if colored:
            # Smooth stationary coloured noise is a negative too, not an event.
            f = np.fft.fftfreq(SAMPLES)
            width = rng.uniform(.11, .35)
            centre = rng.uniform(-.15,.15)
            shape = .35 + np.exp(-((f-centre)/width)**2)
            x = np.fft.ifft(np.fft.fft(x)*shape)
            x /= np.sqrt(np.mean(np.abs(x)**2))
        kind = 'COLORED_NOISE' if colored else 'WHITE_NOISE'
        if label:
            freq = rng.uniform(.05,.40)*rng.choice([-1,1])
            phase = rng.uniform(0,2*np.pi)
            # Alternate independently of noise colour: each event form occurs
            # in both white and coloured noise, avoiding a label shortcut.
            if (index//4) % 2 == 0:
                amp = 10**(rng.uniform(-24,-6)/20)
                x += amp*np.exp(2j*np.pi*freq*t+1j*phase)
                kind = 'TONE_IN_'+kind
            else:
                length = int(rng.integers(1,5))*NFFT
                start = int(rng.integers(0,SAMPLES-length+1))
                amp = 10**(rng.uniform(-15,-2)/20)
                x[start:start+length] += amp*np.exp(2j*np.pi*freq*t[:length]+1j*phase)
                kind = 'BURST_IN_'+kind
        x *= 10**rng.uniform(-3,-.8)
        rows.append(features(x));labels.append(label);kinds.append(kind)
    return np.asarray(rows), np.asarray(labels, np.float64), kinds


def validate_model(model):
    if not isinstance(model,dict) or model.get('schema') != 'DORAM_ML_EVENT_V1' or model.get('feature_names') != FEATURES:
        raise ValueError('supported model schema and exact feature names required')
    if model.get('training_mode') != 'SIMULATED' or model.get('field_validated') is not False:
        raise ValueError('explicit simulated training and unvalidated field provenance required')
    if type(model.get('input_samples')) is not int or model['input_samples'] != SAMPLES:
        raise ValueError(f'input_samples must equal the validated block size {SAMPLES}')
    arrays = []
    for name in ('mean','scale','weights'):
        values = model.get(name)
        if not isinstance(values,list) or len(values) != len(FEATURES) or any(type(v) not in (float,int) for v in values):
            raise ValueError(f'{name} must have {len(FEATURES)} numeric values')
        value = np.asarray(values,float)
        if not np.isfinite(value).all() or np.max(np.abs(value)) > 1e8 or (name == 'scale' and np.any(value <= 0)):
            raise ValueError(f'invalid {name}')
        arrays.append(value)
    for name in ('bias','threshold'):
        value = model.get(name)
        if type(value) not in (float,int) or not math.isfinite(value) or abs(value)>1e8:
            raise ValueError(f'invalid {name}')
    if not 0 < model['threshold'] < 1:
        raise ValueError('threshold must lie strictly between zero and one')
    return (*arrays, float(model['bias']),float(model['threshold']))


def _scores(matrix, model):
    mean, scale, weights, bias, _ = validate_model(model)
    z = np.clip((matrix-mean)/scale,-20,20) @ weights + bias
    return 1/(1+np.exp(-np.clip(z,-40,40)))


def predict(samples, model, input_mode):
    if input_mode not in ('REAL','SIMULATED','UNKNOWN'):
        raise ValueError('explicit input provenance required')
    _,_,_,_,threshold = validate_model(model)
    samples = np.asarray(samples)
    if samples.ndim != 1 or len(samples) != model['input_samples']:
        raise ValueError(f'inference requires exactly {model["input_samples"]} complex IQ samples')
    score = float(_scores(features(samples)[None,:],model)[0])
    return {'mode':input_mode,'training_mode':'SIMULATED','model_status':'RESEARCH_FIELD_UNVALIDATED',
            'event_score':score,'score_semantics':'UNCALIBRATED_LOGISTIC_SCORE',
            'threshold':threshold,'event_candidate':score>=threshold,
            'device_type':'UNKNOWN','human_presence':'UNKNOWN','distance_m':None,
            'source_attribution':'NOT_ESTABLISHED','limits':LIMITS.copy()}


def train_simulated(train_examples=400, test_examples=200, train_seed=20261117, test_seed=20261118):
    for name,value,low in (('train_examples',train_examples,40),('test_examples',test_examples,20)):
        _integer(value,name,low,2000)
        if value % 2:
            raise ValueError(name+' must be even for a balanced split')
    _integer(train_seed,'train_seed',0,2**32-1);_integer(test_seed,'test_seed',0,2**32-1)
    if train_seed == test_seed:
        raise ValueError('independent training and test seeds required')
    start=time.perf_counter()
    x,y,_=_dataset(train_examples,train_seed)
    test,truth,kinds=_dataset(test_examples,test_seed)
    mean=x.mean(axis=0);scale=np.maximum(x.std(axis=0),1e-6)
    z=np.clip((x-mean)/scale,-20,20);weights=np.zeros(len(FEATURES));bias=0.
    for _ in range(700):
        score=1/(1+np.exp(-np.clip(z@weights+bias,-40,40)))
        residual=score-y
        weights-=.12*(z.T@residual/len(y)+.01*weights)
        bias-=.12*float(np.mean(residual))
    model={'schema':'DORAM_ML_EVENT_V1','mode':'SIMULATED','training_mode':'SIMULATED',
           'field_validated':False,'input_samples':SAMPLES,'feature_names':FEATURES.copy(),'mean':mean.tolist(),
           'scale':scale.tolist(),'weights':weights.tolist(),'bias':bias,'threshold':.5,
           'training_seed':train_seed,'training_examples':train_examples,
           'normalization':'training split only','classifier':'L2 regularized logistic regression',
           'scope':'generated narrowband tones and brief bursts against stationary white/coloured noise'}
    scores=_scores(test,model);positive=scores>=model['threshold']
    tp=int(np.sum(positive&(truth==1)));fp=int(np.sum(positive&(truth==0)))
    fn=int(np.sum(~positive&(truth==1)));tn=int(np.sum(~positive&(truth==0)))
    report={'mode':'SIMULATED','field_validated':False,'live_integration':False,
        'block_samples':SAMPLES,'nfft':NFFT,
        'train_seed':train_seed,'test_seed':test_seed,'train_examples':train_examples,
        'test_examples':test_examples,'test_class_balance':{'event':int(sum(truth)),'noise':int(sum(1-truth))},
        'independent_generated_splits':True,'threshold':model['threshold'],
        'threshold_selection':'fixed at 0.5 before held-out evaluation; test split not used in training',
        'confusion':{'true_positive':tp,'false_positive':fp,'false_negative':fn,'true_negative':tn},
        'detection_rate':tp/(tp+fn),'false_alarm_rate_per_block':fp/(fp+tn),
        'false_alarm_rate_units':'fraction of generated negative IQ blocks; not false alerts per minute',
        'feature_names':FEATURES.copy(),'test_kinds':{kind:kinds.count(kind) for kind in sorted(set(kinds))},
        'runtime_s':time.perf_counter()-start,'limits':LIMITS.copy()}
    json.dumps({'model':model,'report':report},allow_nan=False)
    return model,report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--train-simulated',action='store_true',required=True)
    parser.add_argument('--output',type=Path,default=Path('data/ml-research'))
    parser.add_argument('--train-examples',type=int,default=400)
    parser.add_argument('--test-examples',type=int,default=200)
    args=parser.parse_args()
    model,report=train_simulated(args.train_examples,args.test_examples)
    args.output.mkdir(parents=True,exist_ok=True)
    for name,value in [('SIMULATED_model.json',model),('SIMULATED_report.json',report)]:
        (args.output/name).write_text(json.dumps(value,indent=2,allow_nan=False)+'\n')
    print(json.dumps({'mode':'SIMULATED','output':str(args.output),
        'detection_rate':report['detection_rate'],'false_alarm_rate_per_block':report['false_alarm_rate_per_block'],
        'runtime_s':report['runtime_s'],'field_validated':False,'live_integration':False},indent=2))


if __name__=='__main__':
    main()
