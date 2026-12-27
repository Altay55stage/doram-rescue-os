"""Plot recorded I/Q only; never opens or configures a radio."""
import argparse
import json
from pathlib import Path
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('capture', type=Path)
    args = parser.parse_args()
    report = json.loads((args.capture / 'capture.json').read_text())
    samples = np.load(args.capture / 'iq.npy', allow_pickle=False)
    settings = report['device_readback']
    rate = int(settings['sample_rate_sps'])
    center = int(settings['frequency_hz'])
    stable = samples[32768:]
    nfft = 2048
    frames = stable[:stable.size // nfft * nfft].reshape(-1, nfft)
    spectrum = np.mean(np.abs(np.fft.fftshift(np.fft.fft(
        frames * np.hanning(nfft), axis=1), axes=1)) ** 2, axis=0)
    spectrum_db = 10 * np.log10(np.maximum(spectrum / max(float(spectrum.max()), 1e-30), 1e-12))
    frequency = (center + np.fft.fftshift(np.fft.fftfreq(nfft, 1 / rate))) / 1e6
    rails = float(np.mean((np.abs(stable.real) >= 0.999) | (np.abs(stable.imag) >= 0.999)))
    fig, axes = plt.subplots(2, 1, figsize=(11, 7))
    fig.subplots_adjust(bottom=0.22, top=0.90, hspace=0.45, left=0.09, right=0.98)
    fig.suptitle('DORaM — Première réception réelle PlutoSDR', fontsize=17, weight='bold')
    axes[0].plot(frequency, spectrum_db, color='#24556b', linewidth=1)
    axes[0].set(xlabel='Fréquence (MHz)', ylabel='Spectre relatif (pic = 0 dB)', ylim=(-65, 3))
    axes[0].grid(alpha=0.2)
    # Envelope per 256 consecutive samples; time follows the device-reported rate.
    block = 256
    envelope = np.max(np.abs(stable[:stable.size // block * block].reshape(-1, block)), axis=1)
    axes[1].plot(np.arange(envelope.size) * block / rate * 1000, envelope,
                 color='#b4772e', linewidth=1)
    axes[1].set(xlabel='Temps nominal dans les échantillons conservés (ms)',
                ylabel='Amplitude relative maximale')
    axes[1].grid(alpha=0.2)
    fig.text(0.02, 0.025,
             f"{samples.size:,} échantillons · centre {center/1e9:.3f} GHz · AGC actif : {settings['gain_mode']}\n"
             f"{rails:.2%} des échantillons analysés proches de la limite d'échelle. "
             "Puissance non étalonnée ; protocole et émetteur inconnus.\n"
             "Capture courte : continuité USB non vérifiée. Aucune personne ni position identifiée.",
             fontsize=9)
    fig.savefig(args.capture / 'reception.png', dpi=150, bbox_inches='tight')
    print(json.dumps({'sample_count': int(samples.size), 'near_scale_limit_fraction': rails,
                      'plot': str(args.capture / 'reception.png')}, indent=2))


if __name__ == '__main__':
    main()
