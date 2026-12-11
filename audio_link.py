"""音频链路误帧统计：发一串编号探针，记录后统计到达率，并给出调参建议。

先测量再优化：手台音量、距离、机型音频滤波的影响都能落到一个 PER 数字上。
"""
import argparse
import json
import sys
from pathlib import Path

from audio_demo import AUDIO_RATE, build, save_wav, play, add_noise, GRID_HZ
from audio_decode import audio_to_iq, read_wav, record
from audio_rx import AudioReceiver

MAGIC = 0xFA            # 探针帧：[magic][序号 2 字节][29 字节正文]
BODY = 29


def probe(seq, count, text=b''):
    body = (text + b' seq %04d/%04d' % (seq, count))[:BODY]
    return bytes([MAGIC]) + seq.to_bytes(2, 'big') + body.ljust(BODY, b'\x00')


def parse(payload):
    if len(payload) == 32 and payload[0] == MAGIC:
        return int.from_bytes(payload[1:3], 'big')
    return None


def tx(args):
    text = args.text.encode('utf8')
    parts = [probe(s, args.count, text) for s in range(args.count)]
    audio, marks = build(parts, args.repeat, args.cycles/args.grid, args.grid, args.carrier)
    if args.noise_db is not None:
        audio = add_noise(audio, args.noise_db, band_hz=30*args.grid)
    out = args.out or Path('sound/link.wav')
    save_wav(out, audio)
    print(f'已生成 {out}：{args.count} 个探针 × {args.repeat} 遍，'
          f'{len(audio)/AUDIO_RATE:.1f} 秒，占用 {args.carrier-15*args.grid:g}–'
          f'{args.carrier+15*args.grid:g} Hz')
    if not args.no_play:
        play(out)
    print(json.dumps(dict(probes=args.count, repeats=args.repeat,
                          seconds=round(len(audio)/AUDIO_RATE, 2),
                          wav=str(out), grid_hz=args.grid, cycles=args.cycles,
                          carrier_hz=args.carrier), ensure_ascii=True))


def rx(args):
    if args.wav:
        audio = read_wav(args.wav)
        source = str(args.wav)
    else:
        audio = record(args.seconds, args.device, args.gain)
        source = f'microphone {args.device or "default"}'
    iq, fs = audio_to_iq(audio, args.carrier, args.grid)
    packets = AudioReceiver(args.cycles, fs=fs, span_hz=fs/64, step_hz=fs/512).decode(iq)
    seqs = [s for s in (parse(p.payload) for p in packets) if s is not None]
    unique = sorted(set(seqs))
    expected = set(range(args.count))
    missing = sorted(expected - set(unique))
    per = len(missing)/args.count if args.count else 0.0
    print(f'输入 {source}：{len(audio)/AUDIO_RATE:.1f} 秒，CRC 通过 {len(packets)} 帧，'
          f'解析出 {len(seqs)} 个探针（去重 {len(unique)} 个）')
    print(f'到达率 {(1-per)*100:5.1f}%   丢帧 {missing if missing else "无"}')
    if missing:
        if args.cycles < 8:
            print('建议 1：先加长单音 —— --cycles 8（抗混响和抖动都更好）')
        if per < 0.5:
            print('建议 2：只丢个别音频，靠近一点或提高手机音量后重测')
        else:
            print('建议 2：丢一半以上，先确认两端参数一致（--fm / --grid-hz / --cycles），'
                  '再检查手台是否开了语音滤波或压扩')
    print(json.dumps(dict(source=source, probes=args.count, received=len(unique),
                          missing=missing, per=round(per, 4),
                          audio_seconds=round(len(audio)/AUDIO_RATE, 2)), ensure_ascii=True))
    return 0 if not missing else 1


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='cmd', required=True)
    for name in ('tx', 'rx'):
        s = sub.add_parser(name)
        s.add_argument('--count', type=int, default=20, help='探针个数')
        s.add_argument('--fm', action='store_true', help='对讲机 FM 预设')
        s.add_argument('--carrier', type=float, default=None)
        s.add_argument('--grid-hz', type=float, default=None)
        s.add_argument('--cycles', type=int, default=None)
        if name == 'tx':
            s.add_argument('--text', default='BA3RZL FTSK link test')
            s.add_argument('--repeat', type=int, default=1)
            s.add_argument('--noise-db', type=float, default=None)
            s.add_argument('--out', type=Path)
            s.add_argument('--no-play', action='store_true')
        else:
            s.add_argument('--wav', type=Path)
            s.add_argument('--seconds', type=float, default=60.0)
            s.add_argument('--device')
            s.add_argument('--gain', type=float, default=1.0)
    a = p.parse_args(argv)
    a.carrier = a.carrier if a.carrier is not None else (1600.0 if a.fm else 8000.0)
    a.grid = a.grid_hz = a.grid_hz if a.grid_hz is not None else (80.0 if a.fm else GRID_HZ)
    a.cycles = a.cycles if a.cycles is not None else (4 if a.fm else 8)
    if a.count < 1:
        p.error('count 至少为 1')
    try:
        return tx(a) if a.cmd == 'tx' else rx(a)
    except (OSError, ValueError) as exc:
        print(f'FTSK audio link: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
