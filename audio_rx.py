"""h 倍拉伸的 FTSK-4 声学接收机：每个单音持续 h 个周期（32h 采样），用于有房间混响的真实链路。

空口波形每个单音只有 1 个周期（250 µs）；2 ms 的单音在房间里会被混响糊掉。把每个单音拉长到
h 个周期、频率保持不变，判决所需的 31 个频点仍在原来位置：32h 点 FFT 的 (k-15)*h bin 就是
第 k 个音。因此同步、判决、CRC 逻辑与 receiver.py 完全一致，只是窗口长度乘 h。
"""
import numpy as np
from binascii import crc_hqx
from frame import FRAME_SAMPLES, HEADER, N, decode_power
from ftsk_demo import soft_decode
from receiver import Packet

AUDIO_RATE = 16_000       # 48 kHz 录音 ÷ 3
GRID_HZ = 500.0
RADIUS = 64               # 相邻候选的抑制半径（采样）


def header(h):
    """16 个 32 采样的同步音各自重复 h 次，得到 512h 采样的相关模板。"""
    return np.tile(np.asarray(HEADER).reshape(16, N), (1, h)).ravel()


def energies(iq, h):
    """32h 点 FFT，只取 (k-15)*h 这些 bin；h=1 时与 ftsk_demo.energies 相同。"""
    n = N*h
    segment = np.asarray(iq).reshape(31, 4, n)
    spectrum = np.fft.fft(segment, axis=-1)
    bins = ((np.arange(31) - 15)*h) % n
    return np.abs(spectrum[..., bins])**2


class AudioReceiver:
    """整段离线解码。h=1 即标准空口波形，h>1 为抗混响的拉长版本。"""

    def __init__(self, h=1, fs=AUDIO_RATE, span_hz=400.0, step_hz=25.0, threshold=0.03):
        # 门限比空口接收机（0.055）低：音频是离线解码，且 CRC 会拒掉所有假候选；
        # 实测 0.03 在 -20 dB 音频 SNR 下把 8/8 帧全部收回，纯噪声 60 s 仍 0 候选。
        if h < 1:
            raise ValueError('h 至少为 1')
        self.h = int(h)
        self.fs = float(fs)
        self.header = header(self.h)
        self.frame = FRAME_SAMPLES*self.h
        self.threshold = threshold
        offsets = np.arange(-span_hz, span_hz + 0.5*step_hz, step_hz)
        t = 2j*np.pi*np.arange(self.header.size)/self.fs
        self.templates = self.header*np.exp(offsets[:, None]*t)
        self.offsets = offsets

    def _search(self, iq):
        n, m = len(iq), self.header.size
        count = n - m + 1
        if count <= 0:
            return []
        nfft = 1 << (n + m - 1).bit_length()
        data = np.fft.fft(iq, nfft)
        filters = np.fft.fft(self.templates[:, ::-1].conj(), nfft, axis=1)
        corr = np.fft.ifft(filters*data, axis=1)[:, m-1:m-1+count]
        power = np.abs(corr)**2
        bins = power.argmax(axis=0)
        cumulative = np.r_[0.0, np.cumsum(np.abs(iq)**2)]
        energy = cumulative[m:] - cumulative[:-m]
        # 相关峰常常落在两个采样之间（48 kHz 音频重采样到 32Δ 不是整数比）。
        # 只在整数格点上取峰值最多会丢 3 dB，这里用抛物线插值恢复真实峰高。
        amp = np.sqrt(power)
        columns = np.arange(count)
        left = np.zeros(count)
        right = np.zeros(count)
        left[1:] = amp[bins[1:], columns[1:]-1]
        right[:-1] = amp[bins[:-1], columns[:-1]+1]
        peak = amp[bins, columns].copy()
        curvature = left - 2*peak + right
        with np.errstate(divide='ignore', invalid='ignore'):
            delta = 0.5*(left - right)/curvature
        usable = (curvature < 0) & (np.abs(delta) <= 1)
        peak[usable] -= 0.25*(left[usable] - right[usable])*delta[usable]
        scores = np.divide(peak**2, energy*np.vdot(self.header, self.header).real,
                           out=np.zeros(count), where=energy > 0)
        candidates = []
        for i in np.flatnonzero(scores >= self.threshold):
            lo = max(0, i - RADIUS)
            if i == lo + scores[lo:i+RADIUS+1].argmax():
                candidates.append((int(i), float(self.offsets[bins[i]])))
        return candidates

    def _decode(self, iq, start, coarse):
        raw = iq[start:start+self.frame]
        if len(raw) < self.frame:
            return None
        m = self.header.size
        t = 2j*np.pi*np.arange(m)/self.fs
        residual = raw[:m]*self.header.conj()*np.exp(-coarse*t)
        size = 1 << 15
        spectrum = np.fft.fft(residual, n=size)
        offsets = np.arange(-32, 33)
        best = offsets[np.abs(spectrum[offsets]).argmax()]
        freq = float(coarse + best*self.fs/size)
        corrected = raw*np.exp(-2j*np.pi*freq*np.arange(self.frame)/self.fs)
        payload = decode_power(energies(corrected[m:], self.h))
        if payload is None:
            return None
        return Packet(start, freq, payload)

    def decode(self, iq):
        """返回所有 CRC 通过的包，按出现顺序；不会重复接受同一帧。"""
        iq = np.asarray(iq, dtype=np.complex128)
        packets = []
        accepted = 0
        for start, coarse in self._search(iq):
            if start < accepted:
                continue
            packet = self._decode(iq, start, coarse)
            if packet is not None:
                packets.append(packet)
                accepted = start + self.frame
        return packets

    def decode_all(self, iq, codecs=()):
        """一次搜索里自动判断发射端用的是明文还是 FEC，返回 (payload, kind) 列表。

        判断靠内容而不是 CRC：明文帧的载荷首字节是帧头标记（0xF7/0xF8/0xFA），
        FEC 帧的载荷是编码后的比特流，首字节几乎不可能恰好是标记且段号合法。
        明文帧用帧级 CRC 判定；FEC 帧必须**绕过**帧级 CRC（它保护的是编码后的
        字节，任何错都会先被它拒掉），交给码字纠错后再用外层 CRC 判定。
        """
        def looks_plain(block):
            if block[0] == 0xFA:                    # 探针帧
                return True
            if block[0] in (0xF7, 0xF8):            # 旧格式：文本帧 / 校验帧
                return block[2] >= 1 and block[1] < block[2]
            if block[0] in (0xF9, 0xFB):            # 新格式：带 2 字节消息 ID
                return len(block) >= 5 and block[4] >= 1 and block[3] < block[4]
            return False

        iq = np.asarray(iq, dtype=np.complex128)
        out = []
        accepted = 0
        for start, coarse in self._search(iq):
            if start < accepted:
                continue
            raw = iq[start:start+self.frame]
            if len(raw) < self.frame:
                continue
            m = self.header.size
            t = 2j*np.pi*np.arange(m)/self.fs
            residual = raw[:m]*self.header.conj()*np.exp(-coarse*t)
            size = 1 << 15
            spectrum = np.fft.fft(residual, n=size)
            offsets = np.arange(-32, 33)
            best = offsets[np.abs(spectrum[offsets]).argmax()]
            freq = float(coarse + best*self.fs/size)
            corrected = raw*np.exp(-2j*np.pi*freq*np.arange(self.frame)/self.fs)
            symbols = soft_decode(energies(corrected[m:], self.h))
            bits = ((symbols[:, None] >> np.arange(8, -1, -1)) & 1).ravel()
            if bits[-7:].any():
                continue
            block = np.packbits(bits[:-7]).tobytes()       # 32 字节 + 2 字节 CRC
            body, crc = block[:32], block[32:]
            if looks_plain(body) and crc == crc_hqx(body, 0xffff).to_bytes(2, 'big'):
                out.append((body, 'plain'))
            else:
                for codec in codecs:
                    ok, data, _ = codec.decode(body)
                    if ok:
                        out.append((data, codec.name))
                        break
            accepted = start + self.frame
        return out

    def decode_raw(self, iq):
        """FEC 模式用：只查 7 位填充位、不查 CRC，返回每帧的 32 字节载荷。

        FEC 的外层 CRC-16 在纠错之后才校验，所以这里必须先把可能出错的码字原样交出去。
        """
        iq = np.asarray(iq, dtype=np.complex128)
        out = []
        accepted = 0
        for start, coarse in self._search(iq):
            if start < accepted:
                continue
            raw = iq[start:start+self.frame]
            if len(raw) < self.frame:
                continue
            m = self.header.size
            t = 2j*np.pi*np.arange(m)/self.fs
            residual = raw[:m]*self.header.conj()*np.exp(-coarse*t)
            size = 1 << 15
            spectrum = np.fft.fft(residual, n=size)
            offsets = np.arange(-32, 33)
            best = offsets[np.abs(spectrum[offsets]).argmax()]
            freq = float(coarse + best*self.fs/size)
            corrected = raw*np.exp(-2j*np.pi*freq*np.arange(self.frame)/self.fs)
            symbols = soft_decode(energies(corrected[m:], self.h))
            bits = ((symbols[:, None] >> np.arange(8, -1, -1)) & 1).ravel()
            if bits[-7:].any():
                continue
            out.append(np.packbits(bits[:-7]).tobytes()[:32])
            accepted = start + self.frame
        return out
