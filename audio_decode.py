"""从麦克风（或 WAV）解 FTSK-4 音频：48 kHz 实信号 → 载波下变频 → 32 采样/单音的复基带 → 声学接收机。

音频的每个单音被拉长 h 个周期、频率随之降为 1/(h·...) 的同一比例，所以降采样到 fs = 32*grid 后，
复基带样本与空口 128 kS/s 的样本一一对应；判决、CRC 和同步完全复用仓库代码（见 audio_rx.py）。
8 kHz 载波 / 500 Hz 音格用于近距离外放，1600 Hz 载波 / 80 Hz 音格用于手台 FM 语音通道。
"""
import argparse
import json
import sys
import wave
from pathlib import Path

import numpy as np
import fec as fecmod
from audio_rx import AudioReceiver

RATE = 48_000
MAGIC = 0xF7              # 与 audio_demo.frames 一致
PARITY_MAGIC = 0xF8
PARITY_GROUP = 4


def reassemble(payloads):
    """把带序号的文本帧拼回原文，缺一段时尝试用异或校验段修复。"""
    data, parity = {}, {}
    for payload in payloads:
        if len(payload) < 4:
            continue
        if payload[0] == MAGIC:
            index, total = payload[1], payload[2]
            if total < 1 or index >= total:
                continue
            data.setdefault(total, {}).setdefault(index, payload[3:])
        elif payload[0] == PARITY_MAGIC:
            group, total = payload[1], payload[2]
            if total < 1:
                continue
            parity.setdefault(total, {}).setdefault(group, payload[3:])
    if not data:
        return None
    total, chunks = max(data.items(), key=lambda item: len(item[1]))
    chunks, repaired = dict(chunks), []
    for group, block in parity.get(total, {}).items():
        span = [i for i in range(group*PARITY_GROUP, min((group+1)*PARITY_GROUP, total))]
        missing = [i for i in span if i not in chunks]
        if len(missing) == 1:                      # 一组只丢一段才能修
            acc = bytearray(block)
            for i in span:
                if i in chunks:
                    for k, byte in enumerate(chunks[i]):
                        acc[k] ^= byte
            chunks[missing[0]] = bytes(acc)
            repaired.append(missing[0])
    missing = [i for i in range(total) if i not in chunks]
    if missing:
        return dict(total=total, got=len(chunks), missing=missing, repaired=repaired,
                    chunks=dict(chunks), text=None)
    payload = b''.join(chunks[i] for i in range(total)).rstrip(b'\x00')
    return dict(total=total, got=len(chunks), missing=[], repaired=repaired,
                chunks=dict(chunks), text=payload.decode('utf8', 'replace'))


def resample_fft(x, fs_out):
    """复数信号的带限 FFT 重采样；裁剪谱本身就是理想的抗混叠/抗镜像滤波器。"""
    n = len(x)
    m = int(round(n*fs_out/RATE))
    if m == n:
        return x.copy()
    spectrum = np.fft.fftshift(np.fft.fft(x))
    out = np.zeros(m, dtype=np.complex128)
    if m < n:                               # 抽取：只留 ±fs_out/2 以内的谱
        start = n//2 - m//2
        out[:] = spectrum[start:start+m]
    else:                                   # 插值：中间补零
        start = m//2 - n//2
        out[start:start+n] = spectrum
    return np.fft.ifft(np.fft.ifftshift(out))*(m/n)


def audio_to_iq(audio, carrier=8_000.0, grid=500.0):
    """实音频 → 与空口等价的复基带样本，采样率 fs = 32*grid（32 采样/单音）。"""
    x = np.asarray(audio, dtype=np.float64)
    if x.ndim > 1:
        x = x.mean(axis=1)
    x = x - x.mean()
    peak = float(np.abs(x).max())
    if peak > 0:
        x = x/peak*0.9                      # 麦克风增益未知，按峰值归一
    fs = 32.0*grid
    n = np.arange(len(x))
    z = x * np.exp(-2j*np.pi*carrier*n/RATE)
    return resample_fft(z, fs), fs


def read_wav(path):
    with wave.open(str(path)) as w:
        if w.getsampwidth() != 2:
            raise ValueError(f'{path}: 只支持 16-bit PCM WAV')
        rate = w.getframerate()
        channels = w.getnchannels()
        raw = w.readframes(w.getnframes())
    data = np.frombuffer(raw, '<i2').astype(np.float64)/32768.0
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    if rate != RATE:
        # 非 48 kHz 输入用线性插值重采样，够用；产生端固定输出 48 kHz。
        t = np.arange(int(round(len(data)*RATE/rate)))*rate/RATE
        data = np.interp(t, np.arange(len(data)), data)
    return data


def record(seconds, device=None, gain=1.0):
    try:
        import sounddevice as sd
    except ImportError as exc:
        raise RuntimeError('需要先安装采集库：python -m pip install sounddevice') from exc
    if isinstance(device, str) and device.strip().lstrip('-').isdigit():
        device = int(device)                # 允许直接写设备编号
    frames = max(1, int(round(seconds*RATE)))
    data = sd.rec(frames, samplerate=RATE, channels=1, dtype='float32', device=device)
    sd.wait()
    return data[:, 0].astype(np.float64)*gain


def save_wav(path, audio):
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = np.round(np.clip(audio, -1.0, 1.0)*32767).astype('<i2')
    with wave.open(str(path), 'wb') as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(RATE)
        stream.writeframes(pcm.tobytes())


def play(path):
    try:
        import winsound
        winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC)
        return True
    except Exception:
        return False


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument('--wav', type=Path, help='解码已有 WAV，不用麦克风')
    p.add_argument('--seconds', type=float, default=6.0, help='录音时长，默认 6 秒')
    p.add_argument('--fm', action='store_true',
                   help='对讲机 FM 通道：载波 1600 Hz、音格 80 Hz、每音 4 周期（400–2800 Hz）')
    p.add_argument('--carrier', type=float, default=None, help='发射端载波，默认 8000 Hz（--fm 时 1600）')
    p.add_argument('--grid-hz', type=float, default=None, help='发射端音格，默认 500 Hz（--fm 时 80）')
    p.add_argument('--cycles', type=int, default=None,
                   help='每个单音的周期数，必须与发射端一致；默认 8（--fm 时 4）')
    p.add_argument('--fec', choices=['auto', 'off', 'hamming74', 'hamming1511'], default='auto',
                   help='默认 auto：每帧先试明文 CRC，失败再试 FEC，自动判断发射端用哪种；'
                        'off/hamming74/hamming1511 为强制指定，优先于 auto')
    p.add_argument('--device', help='输入设备名或编号（sounddevice 的查询结果）')
    p.add_argument('--gain', type=float, default=1.0, help='录音增益，麦克风太小声时放大')
    p.add_argument('--play', type=Path, help='开始录音时同时播放这个 WAV（自测用）')
    p.add_argument('--save', type=Path, help='把这次录音存成 WAV')
    p.add_argument('--list-devices', action='store_true', help='列出输入设备后退出')
    a = p.parse_args()
    carrier = a.carrier if a.carrier is not None else (1600.0 if a.fm else 8000.0)
    grid = a.grid_hz if a.grid_hz is not None else (80.0 if a.fm else 500.0)
    cycles = a.cycles if a.cycles is not None else (4 if a.fm else 8)
    if a.list_devices:
        try:
            import sounddevice as sd
        except ImportError:
            print('需要先安装采集库：python -m pip install sounddevice', file=sys.stderr)
            return 1
        for index, dev in enumerate(sd.query_devices()):
            if dev['max_input_channels'] > 0:
                print(f'{index:>3}  {dev["max_input_channels"]} in  {dev["name"]}')
        return 0
    if not 1 <= cycles <= 16:
        p.error('cycles 需在 1..16')
    try:
        if a.wav:
            audio = read_wav(a.wav)
            source = str(a.wav)
        else:
            played = play(a.play) if a.play else False
            audio = record(a.seconds, a.device, a.gain)
            source = f'microphone {a.device or "default"} ({a.seconds:g} s)'
            if a.play and not played:
                print('警告：播放失败，只录到了环境声。', file=sys.stderr)
        if a.save:
            save_wav(a.save, audio)
        rms = float(np.sqrt(np.mean(np.square(audio)))) if len(audio) else 0.0
        peak = float(np.abs(audio).max()) if len(audio) else 0.0
        iq, fs = audio_to_iq(audio, carrier, grid)
        receiver = AudioReceiver(cycles, fs=fs, span_hz=fs/64, step_hz=fs/512)
        fec_fixed = 0
        kinds = {}
        if a.fec == 'auto':
            pairs = receiver.decode_all(iq, [fecmod.CODECS['hamming1511'],
                                             fecmod.CODECS['hamming74']])
            payloads = [payload for payload, _ in pairs]
            for _, kind in pairs:
                kinds[kind] = kinds.get(kind, 0) + 1
        else:
            codec = fecmod.get(a.fec)
            if codec is None:
                payloads = [pkt.payload for pkt in receiver.decode(iq)]
            else:
                payloads = []
                for raw in receiver.decode_raw(iq):
                    ok, data, fixed = codec.decode(raw)
                    if ok:
                        payloads.append(data)
                        fec_fixed += fixed
        rows = []
        for index, payload in enumerate(payloads):
            text = _text(payload)
            rows.append(dict(start=index, cfo_hz=0.0, payload=payload.hex(), text=text))
        print(f'输入：{source}，{len(audio)/RATE:.2f} 秒，峰值 {peak:.3f}，RMS {rms:.4f}'
              f'（{20*np.log10(max(rms, 1e-12)):.1f} dBFS）')
        if a.fec == 'auto':
            summary_mode = ('自适应：明文 %d，FEC(15,11) %d，FEC(7,4) %d' %
                            (kinds.get('plain', 0), kinds.get('hamming1511', 0),
                             kinds.get('hamming74', 0)))
            if kinds and 'plain' not in kinds:
                summary_mode += '（发射端在用 FEC）'
        elif a.fec == 'off':
            summary_mode = 'CRC 通过'
        else:
            summary_mode = f'FEC {a.fec} 纠错后'
        print(f'下变频 {carrier:g} Hz（音格 {grid:g} Hz）→ {fs:g} Hz 复基带 {len(iq)} 样本，'
              f'按 {cycles} 周期/单音判决，{summary_mode}，解出帧：{len(rows)}'
              + (f'（共修正 {fec_fixed} 比特）' if fec_fixed else ''))
        for row in rows:
            print(f'  #{row["start"]:>2}  {row["payload"]}  {row["text"]}')
        if not rows:
            print('没有解出帧。检查：1) 音量/设备（python audio_decode.py --list-devices，'
                  '必要时 --device N --gain 5）；2) 发射端与接收端的 --fm/--carrier/--grid-hz/--cycles 是否一致；'
                  '3) 用了 --fec 的话两端必须选同一种。',
                  file=sys.stderr)
        summary = reassemble(payloads)
        unique = list(dict.fromkeys(row['payload'] for row in rows))
        if summary and summary['text'] is not None:
            print(f'重组：{summary["total"]} 段全部到齐（收到 {summary["got"]} 个不同段）')
            if summary['repaired']:
                print(f'校验修复：第 {[i+1 for i in summary["repaired"]]} 段由异或校验段还原')
            print(f'原文：{summary["text"]}')
        elif summary:
            extra = (f'；已修复第 {[i+1 for i in summary["repaired"]]} 段'
                     if summary['repaired'] else '')
            print(f'重组：共 {summary["total"]} 段，只收到 {summary["got"]} 段，缺第 '
                  f'{[i+1 for i in summary["missing"]]} 段{extra}；加长 --repeat 或靠近一点再发一次。')
        print(json.dumps(dict(source=source, carrier_hz=carrier, grid_hz=grid,
                              cycles=cycles, frames=len(rows), unique_segments=len(unique),
                              text=(summary or {}).get('text'),
                              total=(summary or {}).get('total'),
                              missing=(summary or {}).get('missing'),
                              repaired=(summary or {}).get('repaired'),
                              payloads=unique,
                              starts=[r['start'] for r in rows]), ensure_ascii=True))
        return 0 if rows else 1
    except (OSError, ValueError, RuntimeError) as exc:
        print(f'FTSK audio decode: {exc}', file=sys.stderr)
        return 1


def _text(payload):
    """非分帧载荷是 32 字节文字补片，按 UTF-8 尽力显示；分帧载荷由 reassemble 处理。"""
    if len(payload) == 32 and payload[0] in (MAGIC, PARITY_MAGIC):
        return ''
    return payload.rstrip(b'\x00').decode('utf8', 'ignore')


if __name__ == '__main__':
    raise SystemExit(main())
