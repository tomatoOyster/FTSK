"""音频层回归：分帧与异或校验、重组修复，以及一次合成音频的端到端解码。"""
import unittest

import numpy as np

import audio_rx
from audio_decode import reassemble
from audio_demo import AUDIO_RATE, build, frames
from ftsk_demo import BOOK, N, energies, transmit
from frame import HEADER_TONES, pack_symbols


class FramingTests(unittest.TestCase):
    def test_short_text_single_frame(self):
        archive = frames('hi')
        self.assertEqual(len(archive), 1)
        self.assertEqual(archive[0][0], 0xF7)

    def test_parity_follows_each_group(self):
        archive = frames('A'*(29*5))          # 5 段数据 → 2 个校验段
        magics = [frame[0] for frame in archive]
        self.assertEqual(magics, [0xF7]*4 + [0xF8] + [0xF7] + [0xF8])
        self.assertEqual(len(archive), 7)

    def test_parity_is_xor_of_group(self):
        archive = frames('B'*(29*3))          # 3 段数据 + 1 校验
        data = [a[3:] for a in archive if a[0] == 0xF7]
        check = [a for a in archive if a[0] == 0xF8][0]
        expected = np.bitwise_xor.reduce(np.frombuffer(b''.join(data), np.uint8).reshape(-1, 29), axis=0)
        self.assertEqual(list(check[3:]), list(expected))

    def test_no_parity_option(self):
        self.assertEqual(len(frames('A'*60, parity=False)), 3)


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


if __name__ == '__main__':
    unittest.main()
