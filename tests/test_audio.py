"""音频层回归：分帧与异或校验、重组修复，以及一次合成音频的端到端解码。"""
import unittest

import numpy as np

import audio_rx
import fec
from audio_decode import reassemble
from audio_demo import AUDIO_RATE, build, frames
from ftsk_demo import BOOK, N, energies, transmit
from frame import HEADER_TONES, pack_symbols


class FramingTests(unittest.TestCase):
    def test_short_text_single_frame(self):
        archive = frames('hi')
        self.assertEqual(len(archive), 1)
        self.assertEqual(archive[0][0], 0xF9)

    def test_parity_follows_each_group(self):
        archive = frames('A'*(27*5))          # 5 段数据 → 2 个校验段
        magics = [frame[0] for frame in archive]
        self.assertEqual(magics, [0xF9]*4 + [0xFB] + [0xF9] + [0xFB])
        self.assertEqual(len(archive), 7)

    def test_parity_is_xor_of_group(self):
        archive = frames('B'*(27*3))          # 3 段数据 + 1 校验
        data = [a[5:] for a in archive if a[0] == 0xF9]
        check = [a for a in archive if a[0] == 0xFB][0]
        expected = np.bitwise_xor.reduce(np.frombuffer(b''.join(data), np.uint8).reshape(-1, 27), axis=0)
        self.assertEqual(list(check[5:]), list(expected))

    def test_no_parity_option(self):
        self.assertEqual(len(frames('A'*60, parity=False)), 3)

    def test_message_id_depends_on_text(self):
        first, second = frames('同样的话'), frames('同样的话')
        self.assertEqual(first[0][1:3], second[0][1:3])
        self.assertNotEqual(frames('另一句')[0][1:3], first[0][1:3])
        self.assertEqual(len(first[0][1:3]), 2)


class ReassemblyTests(unittest.TestCase):
    def test_roundtrip(self):
        text = 'BA3RZL FTSK audio regression payload'
        summary = reassemble(frames(text))
        self.assertEqual(summary['text'], text)
        self.assertEqual(summary['missing'], [])

    def test_repairs_single_missing_segment(self):
        text = 'C'*70
        archive = frames(text)
        damaged = [frame for i, frame in enumerate(archive) if i != 1]
        summary = reassemble(damaged)
        self.assertEqual(summary['text'], text)
        self.assertEqual(summary['repaired'], [1])

    def test_two_missing_in_group_not_fabricated(self):
        archive = frames('D'*70)
        damaged = [frame for i, frame in enumerate(archive) if i not in (0, 1)]
        summary = reassemble(damaged)
        self.assertIsNone(summary['text'])
        self.assertEqual(summary['missing'], [0, 1])

    def test_different_ids_do_not_mix(self):
        one = frames('第一条消息' * 3)
        other = frames('第二条消息' * 3)
        summary = reassemble(one + other)
        self.assertIn(summary['text'], (('第一条消息' * 3).rstrip('\x00'),
                                        ('第二条消息' * 3).rstrip('\x00')))

    def test_merge_across_receptions(self):
        import tempfile
        import merge
        text = 'merge across receptions ' * 4
        archive = frames(text)
        data = [a for a in archive if a[0] == 0xF9]
        head = reassemble(data[:len(data)//2])
        tail = reassemble(data[len(data)//2:])
        self.assertIsNone(head['text'])
        self.assertIsNone(tail['text'])
        with tempfile.TemporaryDirectory() as tmp:
            first = merge.merge(tmp, head['id'], head['total'], head['chunks'])
            second = merge.merge(tmp, tail['id'], tail['total'], tail['chunks'])
        from audio_decode import summarize
        result = summarize(bytes.fromhex(head['id']), head['total'], second)
        self.assertEqual(result['text'], text)


class ReceiverTests(unittest.TestCase):
    def test_h1_energies_match_standard(self):
        body = transmit(pack_symbols(bytes(32))).astype(np.complex128).ravel()
        self.assertLess(np.abs(audio_rx.energies(body, 1) - energies(body.reshape(31, 4, N))).max(), 1e-6)

    def test_low_snr_still_decodes(self):
        from audio_decode import audio_to_iq
        from audio_demo import add_noise
        from audio_link import parse, probe
        parts = [probe(i, 3) for i in range(3)]
        audio, _ = build(parts, 1, 0.05, 80.0, 1600.0)
        noisy = add_noise(audio, -10.0, seed=1)          # 带内 −10 dB，实测 100%
        iq, fs = audio_to_iq(noisy, 1600.0, 80.0)
        packets = audio_rx.AudioReceiver(4, fs=fs, span_hz=fs/64, step_hz=fs/512).decode(iq)
        self.assertEqual({parse(p.payload) for p in packets}, {0, 1, 2})

    def test_audio_roundtrip(self):
        text = 'audio roundtrip'
        audio, _ = build(frames(text), 1, 0.004, 500.0, 8000.0)
        self.assertGreater(len(audio)/AUDIO_RATE, 1.0)
        from audio_decode import audio_to_iq
        iq, fs = audio_to_iq(audio, 8000.0, 500.0)
        packet = audio_rx.AudioReceiver(2, fs=fs, span_hz=fs/64, step_hz=fs/512).decode(iq)
        self.assertEqual(reassemble([p.payload for p in packet])['text'], text)


class FecTests(unittest.TestCase):
    """可选 FEC：默认不开，开了以后能纠一个符号（9 比特）的突发。"""

    def test_codec_roundtrip(self):
        rng = np.random.default_rng(3)
        for name in ('hamming74', 'hamming1511'):
            codec = fec.get(name)
            data = rng.integers(0, 256, codec.user, dtype=np.uint8).tobytes()
            payload = codec.encode(data)
            self.assertEqual(len(payload), 32)
            ok, got, fixed = codec.decode(payload)
            self.assertTrue(ok, name)
            self.assertEqual(got, data, name)
            self.assertEqual(fixed, 0, name)

    def test_corrects_nine_bit_burst(self):
        rng = np.random.default_rng(5)
        for name in ('hamming74', 'hamming1511'):
            codec = fec.get(name)
            data = rng.integers(0, 256, codec.user, dtype=np.uint8).tobytes()
            bits = np.unpackbits(np.frombuffer(codec.encode(data), dtype=np.uint8))
            bits[40:49] ^= 1                       # 一个 9 比特的符号错误
            ok, got, fixed = codec.decode(np.packbits(bits).tobytes())
            self.assertTrue(ok, name)
            self.assertEqual(got, data, name)
            self.assertEqual(fixed, 9, name)

    def test_audio_end_to_end(self):
        from audio_decode import audio_to_iq
        text = 'FEC end to end'
        codec = fec.get('hamming1511')
        parts = frames(text, fec=codec)
        audio, _ = build(parts, 1, 0.05, 80.0, 1600.0)
        iq, fs = audio_to_iq(audio, 1600.0, 80.0)
        payloads = []
        for raw in audio_rx.AudioReceiver(4, fs=fs, span_hz=fs/64, step_hz=fs/512).decode_raw(iq):
            ok, data, _ = codec.decode(raw)
            if ok:
                payloads.append(data)
        self.assertEqual(reassemble(payloads)['text'], text)

    def test_unknown_codec_rejected(self):
        with self.assertRaises(ValueError):
            fec.get('turbo')

    def test_rs_roundtrip_and_correction(self):
        codec = fec.get('rs')
        rng = np.random.default_rng(11)
        data = rng.integers(0, 256, codec.user, dtype=np.uint8).tobytes()
        payload = codec.encode(data)
        self.assertEqual(len(payload), 32)
        ok, got, fixed = codec.decode(payload)
        self.assertTrue(ok)
        self.assertEqual(got, data)
        for count in (1, 2, 3, 4):
            broken = bytearray(payload)
            for index in rng.choice(32, count, replace=False):
                broken[index] ^= int(rng.integers(1, 256))
            ok, got, fixed = codec.decode(bytes(broken))
            self.assertTrue(ok, count)
            self.assertEqual(got, data, count)
            self.assertEqual(fixed, count, count)

    def test_rs_audio_end_to_end(self):
        from audio_decode import audio_to_iq
        text = 'RS end to end'
        codec = fec.get('rs')
        parts = frames(text, fec=codec)
        audio, _ = build(parts, 1, 0.05, 80.0, 1600.0)
        iq, fs = audio_to_iq(audio, 1600.0, 80.0)
        pairs = audio_rx.AudioReceiver(4, fs=fs, span_hz=fs/64, step_hz=fs/512).decode_all(
            iq, [codec])
        self.assertEqual({kind for _, kind in pairs}, {'rs'})
        self.assertEqual(reassemble([p for p, _ in pairs])['text'], text)

    def test_auto_detects_plain(self):
        from audio_decode import audio_to_iq
        parts = frames('auto detect plain')
        audio, _ = build(parts, 1, 0.05, 80.0, 1600.0)
        iq, fs = audio_to_iq(audio, 1600.0, 80.0)
        rx = audio_rx.AudioReceiver(4, fs=fs, span_hz=fs/64, step_hz=fs/512)
        pairs = rx.decode_all(iq, [fec.CODECS['hamming1511'], fec.CODECS['hamming74']])
        self.assertTrue(pairs)
        self.assertEqual({kind for _, kind in pairs}, {'plain'})

    def test_auto_detects_fec(self):
        from audio_decode import audio_to_iq
        codec = fec.get('hamming1511')
        parts = frames('auto detect fec', fec=codec)
        audio, _ = build(parts, 1, 0.05, 80.0, 1600.0)
        iq, fs = audio_to_iq(audio, 1600.0, 80.0)
        rx = audio_rx.AudioReceiver(4, fs=fs, span_hz=fs/64, step_hz=fs/512)
        pairs = rx.decode_all(iq, [fec.CODECS['hamming1511'], fec.CODECS['hamming74']])
        self.assertTrue(pairs)
        self.assertEqual({kind for _, kind in pairs}, {'hamming1511'})
        text = reassemble([payload for payload, _ in pairs])['text']
        self.assertEqual(text, 'auto detect fec')


if __name__ == '__main__':
    unittest.main()
