"""可选的前向纠错（FEC）：交织 Hamming 码，默认不启用。

开启后，每个 32 字节 PHY 载荷装的不是用户字节，而是 256 比特码字：

======== =========== ========== ===================
方案     码字 × 数量  用户字节   纠正能力
======== =========== ========== ===================
7,4      36          16         每码字 1 比特
15,11    17          21         每码字 1 比特
======== =========== ========== ===================

用户数据末尾带 2 字节 CRC-16，作为 FEC 之后的外层校验。码字按**列**交织：接收端把
256 比特排成 (码字数 × n) 的矩阵再按列读，一个 9 比特的 FTSK 符号错误就会落在 9 个
不同码字上、每个只错 1 比特，正好在 Hamming 的纠错能力之内。

注意：FEC 模式与帧级 CRC 互斥——PHY 的 CRC-16 保护的是编码后的 32 字节，任何比特错
都会整帧被拒，FEC 就没有机会。所以解码端在 FEC 模式下用 ``decode_raw``（只查 7 位
填充）取出码字，纠错后再用外层 CRC-16 判定。
"""
from binascii import crc_hqx

import numpy as np

import rs

PAYLOAD_BITS = 256
CRC_BYTES = 2


class HammingCodec:
    """一段可交织的 Hamming(n, k) 码，直接吃/吐 32 字节载荷。"""

    def __init__(self, n, name):
        self.n = n
        self.name = name
        self.parity = [p for p in (1, 2, 4, 8) if p <= n]
        self.data_pos = [i for i in range(1, n + 1) if i not in self.parity]
        self.k = len(self.data_pos)
        self.codewords = PAYLOAD_BITS // n
        self.bits = self.codewords * self.k
        self.user = (self.bits - 8*CRC_BYTES)//8

    def _encode_codeword(self, bits):
        c = np.zeros(self.n + 1, dtype=np.uint8)
        for pos, b in zip(self.data_pos, bits):
            c[pos] = b
        for p in self.parity:
            v = 0
            for i in range(1, self.n + 1):
                if i != p and (i & p):
                    v ^= c[i]
            c[p] = v
        return c[1:]

    def _decode_codeword(self, bits):
        c = np.zeros(self.n + 1, dtype=np.uint8)
        c[1:] = bits
        s = 0
        for p in self.parity:
            v = 0
            for i in range(1, self.n + 1):
                if i & p:
                    v ^= c[i]
            if v:
                s |= p
        fixed = 0
        if 1 <= s <= self.n:
            c[s] ^= 1
            fixed = 1
        return c[self.data_pos], fixed

    def encode(self, data):
        """用户字节 -> 32 字节载荷。"""
        if len(data) != self.user:
            raise ValueError(f'{self.name} 需要 {self.user} 字节，收到 {len(data)}')
        body = data + crc_hqx(data, 0xffff).to_bytes(CRC_BYTES, 'big')
        bits = np.unpackbits(np.frombuffer(body, dtype=np.uint8))[:self.bits]
        bits = np.pad(bits, (0, self.bits - bits.size))
        words = np.concatenate([self._encode_codeword(bits[i*self.k:(i+1)*self.k])
                                for i in range(self.codewords)])
        grid = words.reshape(self.codewords, self.n)
        serial = np.concatenate([grid[:, j] for j in range(self.n)])
        serial = np.pad(serial, (0, PAYLOAD_BITS - serial.size))[:PAYLOAD_BITS]
        return np.packbits(serial).tobytes()

    def decode(self, payload):
        """32 字节载荷 -> (是否通过外层 CRC, 用户字节, 修正的比特数)。"""
        bits = np.unpackbits(np.frombuffer(payload, dtype=np.uint8))
        if bits.size < PAYLOAD_BITS:
            return False, b'', 0
        grid = np.zeros((self.codewords, self.n), dtype=np.uint8)
        for j in range(self.n):
            grid[:, j] = bits[self.codewords*j:self.codewords*(j+1)]
        decoded, fixed = [], 0
        for i in range(self.codewords):
            done, count = self._decode_codeword(grid[i])
            decoded.append(done)
            fixed += count
        words = np.concatenate(decoded)
        body = np.packbits(words[:self.user*8 + 8*CRC_BYTES]).tobytes()
        data, crc = body[:self.user], body[self.user:]
        ok = crc == crc_hqx(data, 0xffff).to_bytes(CRC_BYTES, 'big')
        return ok, data, fixed


class RSCodec:
    """RS(32,24) over GF(256)：每帧纠最多 4 个错字节，用户数据 22 字节。

    RS 是系统码，编码结果的前 22 字节就是数据本身——直接发的话首字节仍是 0xF9，
    接收端会把它当明文。这里在编码后异或一个固定掩码：首字节变成非帧头，而按字节
    异或不会改变“错在第几个字节”，RS 照样能纠。
    """

    name = 'rs'
    MASK = bytes((i*0x5A + 0x3C) & 0xFF for i in range(rs.N))

    def __init__(self):
        self.user = rs.K - CRC_BYTES          # 24 - 2 = 22 字节

    def encode(self, data):
        if len(data) != self.user:
            raise ValueError(f'{self.name} 需要 {self.user} 字节，收到 {len(data)}')
        body = data + crc_hqx(data, 0xffff).to_bytes(CRC_BYTES, 'big')
        code = rs.encode(body)
        return bytes(b ^ m for b, m in zip(code, self.MASK))

    def decode(self, payload):
        code = bytes(b ^ m for b, m in zip(payload, self.MASK))
        body, fixed = rs.decode(code)
        if body is None:
            return False, b'', 0
        data, crc = body[:self.user], body[self.user:]
        ok = crc == crc_hqx(data, 0xffff).to_bytes(CRC_BYTES, 'big')
        return ok, data, fixed


CODECS = {
    'hamming74': HammingCodec(7, 'hamming74'),
    'hamming1511': HammingCodec(15, 'hamming1511'),
    'rs': RSCodec(),
}


def get(name):
    """按名字取编码器；None / 'off' 表示不用 FEC。"""
    if name in (None, 'off', ''):
        return None
    try:
        return CODECS[name]
    except KeyError:
        raise ValueError(f'未知的 FEC 方案：{name}，可选 {", ".join(CODECS)}') from None
