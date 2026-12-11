"""FTSK-4 的声音预览：把 4 kHz 音格整体降到 500 Hz，渲染成 48 kHz WAV，并验证同一份 IQ 仍能盲收。

两种产物：默认是不带载波的“广播预览”，只适合听；加 --carrier 8000 则把复基带搬到 8 kHz 载波上，
保留正负频率的区别，并按 [magic][序号][总段数][文字] 切成带序号的 32 字节帧，
audio_decode.py 解出后能重排成整句。
"""
import argparse
import json
from binascii import crc_hqx
from pathlib import Path
import wave

import numpy as np
import fec as fecmod
from ftsk_demo import BOOK
from frame import FRAME_SAMPLES, HEADER_TONES, encode_frame, pack_symbols
from receiver import Receiver

AUDIO_RATE = 48_000
GRID_HZ = 500.0          # 4000 Hz 音格 / 8
TONE_MS = 250.0          # 空口上每个单音的时长（32 采样 @ 128 kS/s）
MAGIC = 0xF7             # 旧格式（无消息 ID）：[magic][序号][总段数][29 字节文字]
PARITY_MAGIC = 0xF8      # 旧格式校验帧：[magic][组号][总段数][29 字节异或]
MAGIC_ID = 0xF9          # 新格式：[magic][ID 2B][序号][总段数][27 字节文字]
PARITY_MAGIC_ID = 0xFB   # 新格式校验帧：[magic][ID 2B][组号][总段数][27 字节异或]
PARITY_GROUP = 4         # 每 4 段数据配 1 段异或校验
TEXT_BYTES = 29
ID_BYTES = 2
HEADER_BYTES = 1 + ID_BYTES + 2      # magic + ID + 段号 + 总段数


def frames(text, parity=True, fec=None, msg_id=None):
    """切段并可选加异或校验；每组 4 段，丢任意 1 段都能被校验段修回来。

    每帧带 2 字节消息 ID（默认取整段文字的 CRC-16），这样不同消息的段不会互相
    串台，同一个消息多次接收时也能按键合并。fec 为 None 时每段 27 字节；给定
    fec 编码器时按它的用户容量再收窄（Hamming(7,4) 11 字节、Hamming(15,11) 16 字节）。
    """
    codec = fec if isinstance(fec, fecmod.HammingCodec) else fecmod.get(fec)
    capacity = (TEXT_BYTES + 3) if codec is None else codec.user   # 32 或 FEC 的用户容量
    size = capacity - HEADER_BYTES
    if size < 1:
        raise ValueError('FEC 容量太小，放不下帧头')
    raw = text.encode('utf8')
    parts = [raw[i:i+size] for i in range(0, len(raw), size)] or [b'']
    if len(parts) > 255:
        raise ValueError('一段文字最多 255 段（约 7 KiB）')
    total = len(parts)
    ident = crc_hqx(raw, 0xffff) if msg_id is None else int(msg_id) & 0xFFFF
    id_bytes = ident.to_bytes(ID_BYTES, 'big')
    out = [bytes([MAGIC_ID]) + id_bytes + bytes([i, total]) + part.ljust(size, b'\x00')
           for i, part in enumerate(parts)]
    if parity and total >= 2:
        blocks = []
        for group in range((total + PARITY_GROUP - 1)//PARITY_GROUP):
            first = group*PARITY_GROUP
            last = min(first + PARITY_GROUP, total)
            acc = bytearray(size)
            for i in range(first, last):
                for k, byte in enumerate(out[i][HEADER_BYTES:]):
                    acc[k] ^= byte
            blocks.append(bytes([PARITY_MAGIC_ID]) + id_bytes
                          + bytes([group, total]) + bytes(acc))
        merged = []
        for i, frame in enumerate(out):
            merged.append(frame)
            if (i + 1) % PARITY_GROUP == 0:
                merged.append(blocks.pop(0))
        merged.extend(blocks)          # 最后不满 4 段的那一组
        out = merged
    if codec is not None:
        out = [codec.encode(frame) for frame in out]
    return out


def payloads(text):
    """按字符边界切成 32 字节的 PHY 载荷，不足的部分用同一段文字重复填满。

    如果补零，末尾几十个 9 比特符号全是 0，整段会退化成一个 7.5 kHz 长音；
    重复文字能让 140 个单音都跳起来，听起来才是 FTSK 的轨迹。
    """
    groups, cur, size = [], [], 0
    for ch in text:
        width = len(ch.encode('utf8'))
        if width > 32:
            raise ValueError('单个字符超过 32 字节')
        if size + width > 32:
            groups.append(''.join(cur))
            cur, size = [], 0
        cur.append(ch)
        size += width
    if cur:
        groups.append(''.join(cur))
    frames = []
    for group in groups or ['']:
        raw = group.encode('utf8')
        if not raw:
            frames.append(bytes(32))
            continue
        filler = (group*(32//len(raw) + 2)).encode('utf8')[:32]
        frames.append((raw + filler)[:32])
    return frames


def tones(payload):
    """包头 16 个同步音 + 31 个符号各自的 4 段轨迹。"""
    return np.concatenate([HEADER_TONES, BOOK[pack_symbols(payload)].ravel()])


def render(payload, dwell_s, grid=GRID_HZ, carrier=0.0):
    """把一条轨迹渲染成实信号；每个单音占 dwell_s，相邻音之间相位连续。

    carrier 为 0 时是复基带的实部（正负频率折叠，只适合听）；非 0 时整段复基带
    被搬到该载波上，两侧边带都保留，下变频后能还原出有符号的频点。
    """
    seq = tones(payload)
    n = int(round(dwell_s * AUDIO_RATE))
    if n < 16:
        raise ValueError('dwell 太短')
    t = np.arange(n) / AUDIO_RATE
    out = np.empty(seq.size * n)
    phase = 0.0
    for i, tone in enumerate(seq):
        freq = (float(tone) - 15.0) * grid + carrier
        out[i*n:(i+1)*n] = np.cos(2*np.pi*freq*t + phase)
        phase = (phase + 2*np.pi*freq*n/AUDIO_RATE) % (2*np.pi)
    return out, (seq - 15.0) * grid


def dc_block(x, fc=30.0):
    """一阶高通，去掉中心音落在 0 Hz 时的直流台阶。"""
    r = float(np.exp(-2*np.pi*fc/AUDIO_RATE))
    out = np.empty_like(x)
    px = py = 0.0
    for i, v in enumerate(x):
        py = r*(py + v - px)
        px = v
        out[i] = py
    return out


def fade(x, ms=3.0):
    k = min(len(x)//2, int(ms*AUDIO_RATE/1000))
    ramp = np.linspace(0.0, 1.0, k)**2
    x[:k] *= ramp
    x[-k:] *= ramp[::-1]
    return x


def silence(ms):
    return np.zeros(int(round(ms*AUDIO_RATE/1000)))


def build(parts, repeat, dwell_s, grid=GRID_HZ, carrier=0.0,
          gap_ms=70.0, lead_ms=150.0, tail_ms=400.0):
    pieces, marks = [silence(lead_ms)], []
    offset = len(pieces[0])
    gap = silence(gap_ms)
    for _ in range(repeat):
        for payload in parts:
            block, freq = render(payload, dwell_s, grid, carrier)
            fade(block)
            step = len(block)//len(freq)
            for i, f in enumerate(freq):
                marks.append((offset + i*step, float(f)))
            pieces.append(block)
            pieces.append(gap)
            offset += len(block) + len(gap)
    pieces.append(silence(tail_ms))
    audio = dc_block(np.concatenate(pieces))
    peak = float(np.abs(audio).max())
    if peak <= 0:
        raise ValueError('渲染结果为空')
    return 0.7*audio/peak, np.asarray(marks)


def add_noise(audio, snr_db, seed=0, band_hz=2400.0):
    """加入高斯白噪声，snr_db 指**信号占用带宽内**的信噪比。

    白噪声铺满 0–24 kHz，而 FTSK 只占 band_hz 宽。若按总功率定标，同一个数字
    会因为带宽不同而差 10log10(24000/band_hz) dB（2.4 kHz 时差 10 dB）。这里
    先按带内噪声功率求白噪总功率，再铺到整个频带，标签才和“信号有多强”一致。
    """
    peak = float(np.abs(audio).max())
    active = np.abs(audio) > 0.01*peak
    if not active.any():
        raise ValueError('信号为空，无法定义信噪比')
    if not 0 < band_hz < AUDIO_RATE/2:
        raise ValueError('band_hz 需在 0..24 kHz 之间')
    rms = float(np.sqrt(np.mean(audio[active]**2)))
    noise = np.random.default_rng(seed).normal(size=len(audio))
    # 带内噪声功率 = 总功率 × band_hz/(fs/2)
    noise *= rms/10**(snr_db/20.0)*np.sqrt((AUDIO_RATE/2)/band_hz)
    mixed = audio + noise
    peak = float(np.abs(mixed).max())
    if peak > 0.98:
        mixed *= 0.98/peak
    return mixed


def save_wav(path, audio):
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = np.round(np.clip(audio, -1.0, 1.0)*32767).astype('<i2')
    with wave.open(str(path), 'wb') as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(AUDIO_RATE)
        stream.writeframes(pcm.tobytes())


def baseband(parts, repeat=1, gap=400):
    """真实基带流（128 kS/s CF32），用于回灌接收机验证。"""
    stream = []
    for _ in range(repeat):
        for payload in parts:
            stream.append(np.zeros(gap, dtype=np.complex64))
            stream.append(encode_frame(payload))
    stream.append(np.zeros(FRAME_SAMPLES + 2048, dtype=np.complex64))
    return np.concatenate(stream)


def verify(iq):
    rx = Receiver()
    got = []
    for i in range(0, len(iq), 403):
        got.extend(p.payload for p in rx.feed(iq[i:i+403]))
    return got


def spectrogram(path, audio, marks, grid=GRID_HZ, carrier=0.0, span_db=38.0):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    win, hop = 128, 32
    frames = 1 + max(0, (len(audio) - win)//hop)
    idx = np.arange(win)[None, :] + hop*np.arange(frames)[:, None]
    spec = np.abs(np.fft.rfft(audio[idx]*np.hanning(win), axis=1)).T
    spec = spec/max(float(spec.max()), 1e-12)      # 峰值归一到 0 dB，显示范围才有意义
    db = 20*np.log10(np.maximum(spec, 1e-6))
    fig, ax = plt.subplots(figsize=(13, 5.2), dpi=150)
    extent = (0.0, len(audio)/AUDIO_RATE, 0.0, AUDIO_RATE/2000)
    ax.imshow(db, origin='lower', aspect='auto', extent=extent, cmap='magma',
              vmin=-span_db, vmax=0.0)
    times = marks[:, 0]/AUDIO_RATE
    if carrier:
        # 实信号只在 载波+基带频点 处有谱线；负的基带频点落在载波下方，不产生镜像。
        ax.scatter(times, (carrier + marks[:, 1])/1000.0, s=5, color='#35d0ff',
                   alpha=0.85, label='ideal trajectory')
        top = (carrier + 15.0*grid)/1000.0
        title = (f'FTSK-4 passband: 4 kHz -> {grid:g} Hz, carrier {carrier/1000:g} kHz, '
                 f'48 kHz WAV (decodable)')
    else:
        # 实信号里 ±f 折叠成同一根谱线，所以轨迹按 |f| 画。
        ax.scatter(times, np.abs(marks[:, 1])/1000.0, s=6, color='#35d0ff',
                   alpha=0.9, label='ideal trajectory (|f|)')
        top = 15.0*grid/1000.0
        title = (f'FTSK-4 tone grid scaled 1:{4000.0/grid:g} (4 kHz -> {grid:g} Hz), '
                 f'48 kHz WAV, real part')
    ax.set_xlabel('time (s)')
    ax.set_ylabel('audio frequency (kHz)')
    ax.set_xlim(0.0, len(audio)/AUDIO_RATE)
    ax.set_ylim(0.0, top*1.08)
    ax.set_title(title)
    ax.legend(loc='upper right', fontsize=8)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def play(path):
    try:
        import winsound
        winsound.PlaySound(str(path), winsound.SND_FILENAME)
        return True
    except Exception:
        return False


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('text', nargs='?', default='嗡嗡嗡')
    p.add_argument('--repeat', type=int, default=3, help='整段文字重复几遍')
    p.add_argument('--dwell-ms', type=float, default=None,
                   help='每个单音的时长；不带载波时默认 4，带载波时固定 2')
    p.add_argument('--grid-hz', type=float, default=None,
                   help='相邻单音的频率间隔；不带载波时默认 500，带载波时固定 500')
    p.add_argument('--fm', action='store_true',
                   help='对讲机 FM 通道预设：载波 1600 Hz、音格 80 Hz、每音 4 周期（400–2800 Hz）')
    p.add_argument('--carrier', type=float, default=None,
                   help='非 0 时输出带载波的可解码音频（默认 8000；--fm 时 1600）')
    p.add_argument('--cycle', '--cycles', dest='cycles', type=int, default=None,
                   help='可解码音频每个单音的周期数；默认 8（--fm 时 4），1 为原始比例')
    p.add_argument('--no-parity', action='store_true',
                   help='不加异或校验段（默认每 4 段配 1 段校验，丢 1 段可修复）')
    p.add_argument('--fec', choices=['auto', 'off', 'hamming74', 'hamming1511'], default='auto',
                   help='帧内前向纠错：auto（默认，等同 off，接收端会自己识别）或强制 hamming74/'
                        'hamming1511；手动指定优先于自动')
    p.add_argument('--noise-db', type=float, default=None,
                   help='给成品加高斯白噪声，按信号占用带宽内的信噪比给（0 = 带内等功率）')
    p.add_argument('--out', type=Path, default=Path('sound'))
    p.add_argument('--no-play', action='store_true')
    p.add_argument('--no-png', action='store_true')
    a = p.parse_args()
    if a.fm:
        carrier = a.carrier if a.carrier is not None else 1600.0
        grid = a.grid_hz if a.grid_hz is not None else 80.0
        cycles = a.cycles if a.cycles is not None else 4
    else:
        carrier = a.carrier or 0.0
        grid = a.grid_hz if a.grid_hz is not None else GRID_HZ
        cycles = a.cycles
    if carrier:
        cycles = cycles if cycles is not None else 8
        if not 1 <= cycles <= 16:
            p.error('cycles 需在 1..16')
        dwell = cycles*1000.0/grid
        if a.dwell_ms is not None and abs(a.dwell_ms - dwell) > 1e-6:
            p.error(f'可解码音频的音长由 --cycles 决定：dwell = cycles/grid = {dwell:g} ms，'
                   '不要再单独给 --dwell-ms')
    else:
        dwell = a.dwell_ms if a.dwell_ms is not None else 4.0
        cycles = max(1, int(round(dwell*grid/1000.0)))
    if a.repeat < 1 or not 0.5 <= dwell <= 500:
        p.error('repeat 至少为 1，dwell-ms 需在 0.5..500')
    if not 20 <= grid <= 1500:
        p.error('grid-hz 需在 20..1500（上限受 48 kHz 奈奎斯特限制）')
    if carrier:
        if carrier - 15*grid <= 100 or carrier + 15*grid >= AUDIO_RATE/2 - 200:
            p.error('载波太靠近 0 Hz 或 24 kHz 奈奎斯特')
        if a.fm and not (250 <= carrier - 15*grid and carrier + 15*grid <= 3050):
            p.error(f'--fm 的占用带是 {carrier-15*grid:g}..{carrier+15*grid:g} Hz，'
                   '超出了手台 300–3000 Hz 音频通道；用默认 80 Hz 音格 / 1600 Hz 载波')
    stem = 'ftsk-fm' if a.fm else ('ftsk-passband' if carrier else 'ftsk-preview')
    if a.noise_db is not None and not -40 <= a.noise_db <= 40:
        p.error('noise-db 需在 -40..40')
    if a.noise_db is not None:
        stem += f'-noise{a.noise_db:g}dB'
    try:
        codec = fecmod.get(None if a.fec == 'auto' else a.fec)
        parts = frames(a.text, parity=not a.no_parity, fec=codec) if carrier else payloads(a.text)
        if codec is not None:
            stem += f'-fec{codec.name}'
        audio, marks = build(parts, a.repeat, dwell/1000.0, grid, carrier)
        if a.noise_db is not None:
            band = 30*grid if carrier else 15*grid      # 信号占用的音频宽度
            audio = add_noise(audio, a.noise_db, band_hz=band)
        iq = baseband(parts, repeat=a.repeat)
        got = verify(iq)
        if not all(q in got for q in parts):
            raise ValueError('回灌接收机没有还原出全部载荷')
        a.out.mkdir(parents=True, exist_ok=True)
        wav = a.out/f'{stem}.wav'
        save_wav(wav, audio)
        iq_path = a.out/'ftsk-packets.cf32'
        iq_path.write_bytes(iq.astype('<c8').tobytes())
        png = None
        if not a.no_png:
            png = a.out/f'{stem}.png'
            # 有噪声时噪声底本身就高，收窄显示动态范围才看得见音线。
            spectrogram(png, audio, marks, grid, carrier,
                        span_db=24.0 if a.noise_db is not None else 38.0)
        played = False if a.no_play else play(wav)
        print(f'已生成 {wav}（{len(audio)/AUDIO_RATE:.2f} 秒，{len(parts)} 个包 × {a.repeat} 遍）；'
              f'同一批帧回灌接收机，盲收 {len(got)} 帧，载荷全部还原。')
        if a.fm:
            print(f'FM 通道音频：占用 {carrier-15*grid:g}–{carrier+15*grid:g} Hz，'
                  f'每音 {cycles} 周期（{dwell:g} ms），可直接用手台 FM 发；'
                  '解码用 python audio_decode.py --fm')
        elif carrier:
            print(f'这段音频带 {carrier:g} Hz 载波、每音 {cycles} 个周期，可以外放后用 '
                  f'python audio_decode.py --seconds {len(audio)/AUDIO_RATE + 1:.0f} '
                  f'--cycles {cycles} 从麦克风解回来。')
        print(json.dumps(dict(
            text=a.text, packets=[q.hex() for q in parts], repeats=a.repeat,
            tones_per_packet=int(tones(parts[0]).size), dwell_ms=dwell, cycles=cycles,
            grid_hz=grid, carrier_hz=carrier, true_dwell_ms=TONE_MS, noise_db=a.noise_db,
            fm=bool(a.fm), audio_seconds=round(len(audio)/AUDIO_RATE, 3),
            wav=str(wav), png=str(png) if png else None, iq=str(iq_path),
            decoded_frames=len(got), round_trip=all(q in got for q in parts),
            played=played, decodable=bool(carrier)), ensure_ascii=True, indent=2))
    except (OSError, ValueError) as exc:
        p.exit(1, f'FTSK audio: {exc}\n')


if __name__ == '__main__':
    main()
