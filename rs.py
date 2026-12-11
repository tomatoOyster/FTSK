"""Reed-Solomon over GF(256)，缩短码 RS(32,24)：每 32 字节载荷纠最多 4 个错字节。

为什么是 RS(32,24)：帧载荷固定 32 字节，8 个校验字节（码率 0.75）可以在 9 比特符号
突发（跨 2 个字节）下纠正约 2 个符号错误，码率还比 Hamming(15,11) 的 0.66 高。

实现：GF(256) 用本原多项式 0x11D；系统码，校验字节是 data·x^8 mod g(x)；
解码用 Berlekamp-Massey 求错误定位多项式，Chien 搜索定位，Forney 求错误值。
"""
PRIM = 0x11D
NSYM = 8
N = 32
K = N - NSYM

EXP = [0]*512
LOG = [0]*256
_x = 1
for _i in range(255):
    EXP[_i] = _x
    LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= PRIM
for _i in range(255, 512):
    EXP[_i] = EXP[_i-255]


def mul(a, b):
    if a == 0 or b == 0:
        return 0
    return EXP[LOG[a] + LOG[b]]


def div(a, b):
    if b == 0:
        raise ZeroDivisionError
    if a == 0:
        return 0
    return EXP[(LOG[a] - LOG[b]) % 255]


def power(a, n):
    if a == 0:
        return 0
    return EXP[(LOG[a]*n) % 255]


def poly_mul(p, q):
    out = [0]*(len(p) + len(q) - 1)
    for i, a in enumerate(p):
        if a:
            for j, b in enumerate(q):
                out[i+j] ^= mul(a, b)
    return out


def generator():
    g = [1]
    for i in range(NSYM):
        g = poly_mul(g, [1, EXP[i]])
    return g


GEN = generator()


def encode(data):
    """24 字节数据 → 32 字节码字。"""
    if len(data) != K:
        raise ValueError(f'RS 需要 {K} 字节')
    msg = list(data) + [0]*NSYM
    for i in range(K):
        coef = msg[i]
        if coef:
            for j in range(1, NSYM + 1):
                msg[i+j] ^= mul(GEN[j], coef)
    return bytes(data) + bytes(msg[K:])


def _syndromes(block):
    """S_i = block(α^i)，block[0] 是最高次项。"""
    out = []
    for i in range(NSYM):
        acc = 0
        for b in block:
            acc = mul(acc, EXP[i]) ^ b
        out.append(acc)
    return out


def _berlekamp(synd):
    C = [1]
    B = [1]
    L = 0
    m = 1
    b = 1
    for n in range(NSYM):
        d = synd[n]
        for i in range(1, L + 1):
            d ^= mul(C[i], synd[n-i])
        if d == 0:
            m += 1
            continue
        T = C[:]
        coef = div(d, b)
        need = len(B) + m - len(C)
        if need > 0:
            C += [0]*need
        for j, v in enumerate(B):
            C[j+m] ^= mul(coef, v)
        if 2*L <= n:
            L = n + 1 - L
            B = T
            b = d
            m = 1
        else:
            m += 1
    return C[:L+1]


def _eval(poly, x):
    """霍纳求值，poly[0] 是最高次项。"""
    acc = 0
    for c in poly:
        acc = mul(acc, x) ^ c
    return acc


def _eval_asc(poly, x):
    """升幂求值：poly[0] 是常数项（错误定位多项式就是这么存的）。"""
    acc = 0
    p = 1
    for c in poly:
        if c:
            acc ^= mul(c, p)
        p = mul(p, x)
    return acc


def _deriv_asc(poly):
    """升幂形式导数：x^{i-1} 的系数是 i·c_i，特征 2 下只剩奇数 i。"""
    out = [0]*max(0, len(poly)-1)
    for i in range(1, len(poly)):
        if i % 2 == 1:
            out[i-1] = poly[i]
    return out or [0]


def decode(block):
    """32 字节码字 → (24 字节数据, 纠正的错误数)；解不开返回 (None, 0)。"""
    if len(block) != N:
        return None, 0
    synd = _syndromes(block)
    if not any(synd):
        return bytes(block[:K]), 0
    loc = _berlekamp(synd)
    L = len(loc) - 1
    if L == 0 or 2*L > NSYM:
        return None, 0
    positions = []
    for p in range(N):
        x_inv = EXP[(-(N-1-p)) % 255]
        if _eval_asc(loc, x_inv) == 0:
            positions.append(p)          # block[p] 出错
    if len(positions) != L:
        return None, 0
    # Ω(x) = S(x)·Λ(x) mod x^8（升幂）
    omega = [0]*NSYM
    for i, s in enumerate(synd):
        for j, c in enumerate(loc):
            if i + j < NSYM:
                omega[i+j] ^= mul(s, c)
    dloc = _deriv_asc(loc)
    out = bytearray(block)
    for p in positions:
        # 位置 p 对应 X = α^{N-1-p}
        X = EXP[(N-1-p) % 255]
        X_inv = EXP[(-(N-1-p)) % 255]
        num = _eval_asc(omega, X_inv)
        den = _eval_asc(dloc, X_inv)
        if den == 0:
            return None, 0
        e = div(mul(X, num), den)
        out[p] ^= e
    return bytes(out[:K]), len(positions)
