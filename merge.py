"""跨次接收合并：按消息 ID 把多次收到的段存盘并取并集。

同一个消息 ID 的段可以来自不同时间、不同设备、不同次解码——只要段号不冲突就能拼起来。
每段存 27 字节的十六进制，单条消息的存档只有几 KB，适合长期累积。

规则：已存的段优先保留，不做覆盖（避免把一次错误覆盖到一次正确上）；总段数变了说明
ID 碰撞或根本不是同一条消息，直接重新开始，不混合。
"""
import json
from pathlib import Path


def store_path(directory, ident):
    return Path(directory)/f'{ident}.json'


def merge(directory, ident, total, chunks):
    """把这次收到的段并入历史，返回合并后的 {index: bytes}。"""
    path = store_path(directory, ident)
    path.parent.mkdir(parents=True, exist_ok=True)
    merged = {}
    if path.exists():
        try:
            doc = json.loads(path.read_text(encoding='utf8'))
        except (OSError, ValueError):
            doc = {}
        if doc.get('total') == total:
            merged = {int(k): bytes.fromhex(v) for k, v in doc.get('chunks', {}).items()}
    for index, chunk in chunks.items():
        merged.setdefault(int(index), bytes(chunk))
    path.write_text(json.dumps({'id': ident, 'total': total,
                                'chunks': {str(k): v.hex()
                                           for k, v in sorted(merged.items())}},
                               ensure_ascii=False, indent=1), encoding='utf8')
    return merged
