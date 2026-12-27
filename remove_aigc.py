import argparse
import mmap
import os
import tempfile
from bisect import bisect_right
from pathlib import Path
from struct import error as StructError
from struct import pack_into, unpack_from


def boxes(data, start, end):
    while start < end:
        if end - start < 8:
            raise ValueError("MP4 结构不完整")
        size, kind = unpack_from(">I4s", data, start)
        header = 8
        if size == 1:
            size = unpack_from(">Q", data, start + 8)[0]
            header = 16
        elif size == 0:
            size = end - start
        if size < header or start + size > end:
            raise ValueError("MP4 数据块长度异常")
        yield kind, start, start + header, start + size
        start += size


def number(data, pos):
    return unpack_from(">I", data, pos)[0]


def shrink(data, pos, delta):
    size = number(data, pos)
    if size == 1:
        size = unpack_from(">Q", data, pos + 8)[0]
        pack_into(">Q", data, pos + 8, size - delta)
    elif size:
        pack_into(">I", data, pos, size - delta)


def clean_meta(data, box_start, start, end, cuts):
    children = list(boxes(data, start + 4, end))
    fields = {item[0]: item for item in children}
    if b"iloc" in fields:
        raise ValueError("暂不支持含 iloc 的 MP4")
    if b"ilst" in fields and b"keys" not in fields:
        _, ls, lp, le = fields[b"ilst"]
        tags = list(boxes(data, lp, le))
        encoders = [(left, right) for k, left, _, right in tags if k == b"\xa9too"]
        if not encoders:
            return 0
        if len(tags) == len(encoders) and fields.keys() <= {b"hdlr", b"ilst"}:
            cuts.append((box_start, end))
            return end - box_start
        cuts.extend(encoders)
        removed = sum(right - left for left, right in encoders)
        shrink(data, ls, removed)
        return removed
    if not {b"keys", b"ilst"} <= fields.keys():
        return 0
    _, ks, kp, ke = fields[b"keys"]
    _, ls, lp, le = fields[b"ilst"]
    keys = list(boxes(data, kp + 8, ke))
    if len(keys) != number(data, kp + 4):
        raise ValueError("元数据键数量异常")
    first_cut = len(cuts)
    removed = 0
    for kind, left, payload, right in children:
        if kind == b"free" and left in (ke, le) and not any(data[payload:right]):
            cuts.append((left, right))
            removed += right - left
    mapping = {}
    key_bytes = 0
    for index, (kind, left, payload, right) in enumerate(keys, 1):
        if kind == b"mdta" and data[payload:right].lower() in (b"aigc", b"encoder"):
            cuts.append((left, right))
            key_bytes += right - left
        else:
            mapping[index] = len(mapping) + 1
    if not key_bytes:
        return removed
    value_bytes = 0
    for kind, left, _, right in boxes(data, lp, le):
        index = int.from_bytes(kind, "big")
        if not 1 <= index <= len(keys):
            raise ValueError("元数据索引异常")
        if index in mapping:
            pack_into(">I", data, left + 4, mapping[index])
        else:
            cuts.append((left, right))
            value_bytes += right - left
    if not mapping and fields.keys() <= {b"hdlr", b"keys", b"ilst"}:
        cuts[first_cut:] = [(box_start, end)]
        return end - box_start
    pack_into(">I", data, kp + 4, len(mapping))
    shrink(data, ks, key_bytes)
    shrink(data, ls, value_bytes)
    return removed + key_bytes + value_bytes


def scan(data, start, end, cuts, tables):
    total = 0
    for kind, left, payload, right in boxes(data, start, end):
        if kind in (b"moof", b"mvex", b"sidx", b"mfra", b"iloc", b"saio"):
            raise ValueError("暂不支持分片或含额外偏移表的 MP4")
        if kind == b"stbl":
            entries = {k: (p, e) for k, _, p, e in boxes(data, payload, right)}
            if b"saio" in entries:
                raise ValueError("暂不支持加密轨道")
            tables.append(entries)
            continue
        first_cut = len(cuts)
        if kind == b"meta":
            delta = clean_meta(data, left, payload, right, cuts)
        elif kind in (b"moov", b"udta", b"trak", b"mdia", b"minf"):
            delta = scan(data, payload, right, cuts, tables)
        else:
            continue
        if kind == b"udta" and delta and delta == right - payload:
            cuts[first_cut:] = [(left, right)]
            delta = right - left
        elif delta < right - left:
            shrink(data, left, delta)
        total += delta
    return total


def offsets(data, table):
    kind = b"co64" if b"co64" in table else b"stco"
    fmt = ">Q" if kind == b"co64" else ">I"
    width = 8 if kind == b"co64" else 4
    start, end = table[kind]
    if start + 8 + width * number(data, start + 4) != end:
        raise ValueError("块偏移表长度异常")
    for pos in range(start + 8, end, width):
        yield pos, fmt, unpack_from(fmt, data, pos)[0]


def avc_width(data, table):
    start, end = table[b"stsd"]
    entries = list(boxes(data, start + 8, end))
    if not any(k in (b"avc1", b"avc3") for k, *_ in entries):
        return 0
    if len(entries) != 1:
        raise ValueError("暂不支持多种视频样本描述")
    _, _, payload, stop = entries[0]
    for kind, _, p, e in boxes(data, payload + 78, stop):
        if kind == b"avcC" and p + 5 <= e:
            return (data[p + 4] & 3) + 1
    raise ValueError("缺少 AVC 配置")


def encoder_sei(data, start, end):
    if data[start] & 31 != 6 or data[start + 1 : start + 2] != b"\x05":
        return False
    pos = start + 2
    size = 0
    while pos < end and data[pos] == 255:
        size += 255
        pos += 1
    if pos >= end:
        return False
    size += data[pos]
    pos += 1
    return (
        size >= 22
        and pos + size + 1 == end
        and data[end - 1] == 128
        and data[pos + 16 : pos + 22] == b"bvc0ot"
    )


def clean_samples(data, table, cuts, media):
    width = avc_width(data, table)
    if not width:
        return
    z, ze = table[b"stsz"]
    count = number(data, z + 8)
    if number(data, z + 4) or z + 12 + count * 4 != ze:
        raise ValueError("需要逐帧样本大小表")
    c, ce = table[b"stsc"]
    runs = list(range(c + 8, ce, 12))
    if not runs or len(runs) != number(data, c + 4) or number(data, runs[0]) != 1:
        raise ValueError("样本分块表异常")
    run = sample = 0
    for chunk, (_, _, pos) in enumerate(offsets(data, table), 1):
        if run + 1 < len(runs) and number(data, runs[run + 1]) == chunk:
            run += 1
        for _ in range(number(data, runs[run] + 4)):
            if sample >= count:
                raise ValueError("样本数量异常")
            slot = z + 12 + sample * 4
            size = number(data, slot)
            end = pos + size
            if not any(lo <= pos < end <= hi for _, lo, hi in media):
                raise ValueError("视频样本越界")
            removed = 0
            while pos < end:
                body = pos + width
                stop = body + int.from_bytes(data[pos:body], "big")
                if not body < stop <= end:
                    raise ValueError("NAL 单元长度异常")
                if encoder_sei(data, body, stop):
                    cuts.append((pos, stop))
                    removed += stop - pos
                pos = stop
            if removed:
                pack_into(">I", data, slot, size - removed)
            sample += 1
    if sample != count:
        raise ValueError("样本数量异常")


def clean(data):
    cuts, tables = [], []
    media = [(left, p, e) for k, left, p, e in boxes(data, 0, len(data)) if k == b"mdat"]
    scan(data, 0, len(data), cuts, tables)
    if data.find(b"bvc0ot") >= 0:
        for table in tables:
            clean_samples(data, table, cuts, media)
    if not cuts:
        return []
    cuts.sort()
    ends, sums = [], [0]
    for left, right in cuts:
        if ends and left < ends[-1]:
            raise ValueError("数据范围重叠")
        ends.append(right)
        sums.append(sums[-1] + right - left)

    def shift(pos):
        return sums[bisect_right(ends, pos)]

    for left, payload, end in media:
        shrink(data, left, shift(end) - shift(payload))
    for table in tables:
        for pos, fmt, offset in offsets(data, table):
            if not any(lo <= offset < hi for _, lo, hi in media):
                raise ValueError("块偏移超出 mdat 数据范围")
            pack_into(fmt, data, pos, offset - shift(offset))
    return cuts


def main():
    parser = argparse.ArgumentParser(
        description="移除 MP4 的 AIGC 和封装工具标签、旧版填充块和 H.264 独立 bvc0ot SEI"
    )
    parser.add_argument("source", type=Path)
    parser.add_argument("-o", "--output", type=Path)
    args = parser.parse_args()
    source = args.source
    target = args.output or source.with_stem(source.stem + "_clean")
    try:
        with (
            source.open("rb") as file,
            mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_COPY) as data,
        ):
            cuts = clean(data)
            if not cuts:
                parser.error("未发现可清理的字段，未写入文件")
            if target.exists() or target.is_symlink():
                parser.error(f"输出已存在，请另选路径：{target}")
            with tempfile.TemporaryDirectory(dir=target.parent) as work:
                pending = Path(work) / "output.mp4"
                with pending.open("xb") as output:
                    start = 0
                    for left, right in cuts + [(len(data), len(data))]:
                        for pos in range(start, left, 1048576):
                            output.write(data[pos : min(left, pos + 1048576)])
                        start = right
                # POSIX 的 rename 会覆盖并发创建的目标。
                if os.name == "nt":
                    pending.rename(target)
                else:
                    os.link(pending, target)
    except (StructError, IndexError, KeyError) as error:
        parser.error(f"MP4 结构不完整或数据表异常：{error}")
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(target)


if __name__ == "__main__":
    main()
