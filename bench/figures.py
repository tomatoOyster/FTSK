"""生成 README 用的插图（小尺寸、低体积），输出到 docs/img/。"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch

from audio_demo import AUDIO_RATE, build, frames
from ftsk_demo import BOOK, FS
from frame import HEADER_TONES, encode_frame, pack_symbols

OUT = ROOT/'docs'/'img'
OUT.mkdir(parents=True, exist_ok=True)
KW = dict(cmap='magma', aspect='auto', origin='lower', interpolation='nearest')
CY = '#35d0ff'


def spec(x, fs, win, hop):
    count = 1 + max(0, (len(x) - win)//hop)
    idx = np.arange(win)[None, :] + hop*np.arange(count)[:, None]
    seg = x[idx]*np.hanning(win)
    if np.iscomplexobj(x):
        s = np.fft.fftshift(np.fft.fft(seg, axis=1), axes=1)
        f = np.fft.fftshift(np.fft.fftfreq(win, 1/fs))
    else:
        s = np.fft.rfft(seg, axis=1)
        f = np.fft.rfftfreq(win, 1/fs)
    db = 20*np.log10(np.maximum(np.abs(s).T/np.abs(s).max(), 1e-6))
    return db, f


def fig_per_curve():
    data = json.loads(Path('bench/waterfall.json').read_text(encoding='utf8'))
    levels = sorted((float(k), v) for k, v in data['results'].items())
    snr = np.array([l for l, _ in levels])
    per = np.array([v['exhaustive']['per'] for _, v in levels])
    lo = np.array([v['exhaustive']['wilson95'][0] for _, v in levels])
    hi = np.array([v['exhaustive']['wilson95'][1] for _, v in levels])
    one = 1/(data['trials_per_level']*2)
    fig, ax = plt.subplots(figsize=(7.6, 4.2), dpi=130)
    ax.errorbar(snr, np.maximum(per, one), yerr=[np.maximum(per, one)-np.maximum(lo, one),
                np.maximum(hi, one)-np.maximum(per, one)], marker='o', capsize=3,
                color='#1f6feb', lw=1.6, label='exhaustive search')
    fast = np.array([max(v['fast']['per'], one) for _, v in levels])
    ax.plot(snr, fast, marker='s', ms=3, ls='--', color='#d29922', lw=1.2, label='fast prefilter')
    ax.set_yscale('log')
    ax.set_xlabel('SNR per complex sample (dB)')
    ax.set_ylabel('packet error rate')
    ax.grid(True, which='both', alpha=0.25)
    ax.set_title('FTSK-4 PER vs SNR, 1,200 packets per level, 95% Wilson bars', fontsize=9)
    ax.legend(fontsize=7, loc='upper right')
    fig.tight_layout()
    fig.savefig(OUT/'per-curve.png')
    plt.close(fig)


def fig_air_frame():
    payload = b'FTSK-4 air interface waveform..'.ljust(32, b'.')
    wave = encode_frame(payload)
    seq = np.concatenate([HEADER_TONES, BOOK[pack_symbols(payload)].ravel()])
    db, f = spec(wave, FS, 32, 32)
    fig, ax = plt.subplots(figsize=(9.5, 3.0), dpi=130)
    ax.imshow(db, extent=(0, len(wave)/FS, f[0]/1000, f[-1]/1000), vmin=-40, vmax=0, **KW)
    ax.scatter(np.arange(seq.size)*32/FS, (seq-15.0)*4.0, s=4, color=CY, alpha=0.8)
    ax.set_xlim(0, len(wave)/FS)
    ax.set_ylim(-62, 62)
    ax.set_xlabel('time (s)')
    ax.set_ylabel('baseband (kHz)')
    ax.set_title('One FTSK-4 frame at 128 kS/s: 16 sync tones + 31 symbols x 4 tones = 35 ms', fontsize=9)
    fig.tight_layout()
    fig.savefig(OUT/'air-frame.png')
    plt.close(fig)


def fig_links():
    text = 'FTSK spectral study payload!!'
    parts = frames(text)
    fig, axs = plt.subplots(2, 1, figsize=(9.5, 4.6), dpi=130)
    for ax, carrier, grid, cycles, tone, title in (
            (axs[0], 8000.0, 500.0, 8, 768, 'passband link: 0.5-15.5 kHz, 8 cycles/tone (16 ms)'),
            (axs[1], 1600.0, 80.0, 4, 768, 'handheld FM link: 400-2800 Hz, 4 cycles/tone (50 ms)')):
        audio, marks = build(parts, 1, cycles/grid, grid, carrier)
        db, f = spec(audio, AUDIO_RATE, tone, tone//4)
        ax.imshow(db, extent=(0, len(audio)/AUDIO_RATE, 0, f[-1]/1000), vmin=-28, vmax=0, **KW)
        ax.scatter(marks[:, 0]/AUDIO_RATE, (carrier+marks[:, 1])/1000, s=2.5, color=CY, alpha=0.7)
        ax.set_ylim(0, 3.2 if grid == 80 else 16.5)
        ax.set_xlim(0, len(audio)/AUDIO_RATE)
        ax.set_title(title, fontsize=8)
        ax.set_ylabel('audio (kHz)', fontsize=7)
    axs[1].set_xlabel('time (s)')
    fig.tight_layout()
    fig.savefig(OUT/'links.png')
    plt.close(fig)


def fig_tones():
    text = 'FTSK'
    parts = frames(text)
    fig, axs = plt.subplots(2, 1, figsize=(9.5, 4.2), dpi=130)
    for ax, cycles, title in ((axs[0], 1, 'h=1: 2 ms per tone, one cycle (fails in a room)'),
                              (axs[1], 8, 'h=8: 16 ms per tone, eight cycles (decodes)')):
        audio, marks = build(parts, 1, cycles/500.0, 500.0, 8000.0)
        db, f = spec(audio, AUDIO_RATE, 96*cycles, 24*cycles)
        ax.imshow(db, extent=(0, len(audio)/AUDIO_RATE, 0, f[-1]/1000), vmin=-30, vmax=0, **KW)
        ax.set_xlim(0, len(audio)/AUDIO_RATE)
        ax.set_ylim(0, 16.5)
        ax.set_title(title, fontsize=8)
        ax.set_ylabel('audio (kHz)', fontsize=7)
    axs[1].set_xlabel('time (s)')
    fig.tight_layout()
    fig.savefig(OUT/'tones.png')
    plt.close(fig)


def fig_architecture():
    fig, ax = plt.subplots(figsize=(9.6, 2.6), dpi=130)
    ax.set_xlim(0, 10)
    ax.set_ylim(0, 3)
    ax.axis('off')
    boxes = [(0.15, 1.75, 1.6, 0.75, 'text\n29 B segments'),
             (2.0, 1.75, 1.7, 0.75, 'FTSK frames\n140 tones, 7 s'),
             (3.95, 1.75, 1.75, 0.75, 'audio\n400-2800 Hz'),
             (5.95, 1.75, 1.75, 0.75, 'FM 430-440 MHz\n12.5 kHz channel'),
             (7.95, 1.75, 1.75, 0.75, 'decode\n31 bins + CRC')]
    for x, y, w, h, label in boxes:
        ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle='round,pad=0.04',
                                    fc='#eef3fb', ec='#3b5bdb', lw=1.0))
        ax.text(x+w/2, y+h/2, label, ha='center', va='center', fontsize=7.5)
    for i in range(len(boxes)-1):
        x0 = boxes[i][0]+boxes[i][2]
        x1 = boxes[i+1][0]
        ax.add_patch(FancyArrowPatch((x0+0.03, 2.12), (x1-0.03, 2.12),
                                     arrowstyle='-|>', mutation_scale=9, color='#3b5bdb'))
    ax.text(0.15, 1.15, 'TX: bits -> CRC -> 31 symbols x 9 bit -> 140 tones -> audio (phone speaker into the radio)',
            fontsize=7.5, color='#333')
    ax.text(0.15, 0.78, 'RX: radio earphone socket -> sound card -> 32 samples per tone -> 31-bin energies -> CRC -> segments',
            fontsize=7.5, color='#333')
    ax.text(0.15, 0.40, 'One pass at 37 bit/s; the same frame fits a 2.4 kHz FM voice channel.',
            fontsize=7.5, color='#666')
    fig.tight_layout()
    fig.savefig(OUT/'architecture.png')
    plt.close(fig)


fig_architecture()
fig_per_curve()
fig_air_frame()
fig_links()
fig_tones()
for p in sorted(OUT.glob('*.png')):
    print(f'{p.name:18} {p.stat().st_size/1024:6.1f} KB')
