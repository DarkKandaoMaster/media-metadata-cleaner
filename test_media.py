import shutil
import struct
import subprocess
import sys
import zlib
from pathlib import Path

import pytest
from PIL import Image, PngImagePlugin


def run(*args, video=False):
    script = "remove_aigc.py" if video else "strip_metadata.py"
    return subprocess.run([sys.executable, "-X", "utf8", Path(__file__).with_name(script), *args],
                          encoding="utf-8", capture_output=True, timeout=30)


def png(path, color="green"):
    meta = PngImagePlugin.PngInfo()
    meta.add_text("Description", "remove me")
    path.parent.mkdir(exist_ok=True)
    Image.new("RGBA", (8, 6), color).save(path, pnginfo=meta)
    return path


def test_inplace(tmp_path):
    path = png(tmp_path / "图片 一.png")
    assert b"remove me" in path.read_bytes()
    result = run("--inplace", path)
    assert result.returncode == 0, result.stderr
    assert b"remove me" not in path.read_bytes()
    with Image.open(path) as image:
        assert image.getpixel((2, 3)) == (0, 128, 0, 255)
    assert "无需处理" in run(path).stdout


@pytest.mark.parametrize("fmt", ["PNG", "WEBP", "JPEG"])
def test_frames(tmp_path, fmt):
    src = tmp_path / ("原 图." + fmt.lower())
    dst = tmp_path / ("导 出." + fmt.lower())
    frames = [Image.new("RGB", (12, 8), c) for c in ("red", "blue")]
    options = {"exif": Image.Exif()}
    options["exif"][270] = "description"
    if fmt != "JPEG":
        options.update(save_all=True, append_images=frames[1:], duration=120)
    frames[0].save(src, **options)
    before = src.read_bytes()
    result = run(src, "-o", dst)
    assert result.returncode == 0, result.stderr
    assert src.read_bytes() == before and b"description" not in dst.read_bytes()
    with Image.open(src) as original, Image.open(dst) as clean:
        assert getattr(clean, "n_frames", 1) == (1 if fmt == "JPEG" else 2)
        for i in range(getattr(clean, "n_frames", 1)):
            original.seek(i)
            clean.seek(i)
            assert original.tobytes() == clean.tobytes()


def test_force_batch_collisions(tmp_path):
    src = tmp_path / "输入"
    src.mkdir()
    first = png(src / "一" / "重名.png")
    second = png(src / "二" / "重名.png", "red")
    before = [p.read_bytes() for p in (first, second)]
    dst = tmp_path / "输出"
    result = run("-r", src, "-f", "-o", dst)
    assert result.returncode != 0 and "冲突" in result.stderr
    assert not (dst / "重名_clean.png").exists()
    assert [p.read_bytes() for p in (first, second)] == before


def test_force_overwrites_another_input(tmp_path):
    first = png(tmp_path / "照片.png")
    second = png(tmp_path / "照片_clean.png", "red")
    before = second.read_bytes()
    result = run(first, second, "-f", "-o", tmp_path)
    assert result.returncode != 0
    assert second.read_bytes() == before


def test_no_inplace_symlink(tmp_path):
    src = png(tmp_path / "源.png")
    link = tmp_path / "链接.png"
    try:
        link.symlink_to(src)
    except OSError:
        pytest.skip("需要创建符号链接的权限")
    before = src.read_bytes()
    result = run("--inplace", link)
    assert result.returncode != 0 and link.is_symlink()
    assert src.read_bytes() == before


def test_motion_photo_inplace(tmp_path):
    path = tmp_path / "动态照片.jpg"
    Image.new("RGB", (10, 8)).save(path)
    original = path.read_bytes() + b"\x00\x00\x00\x10ftypisom\x00\x00\x00\x00"
    path.write_bytes(original)
    result = run("--inplace", path)
    assert result.returncode != 0 and "JPEG" in result.stderr
    assert path.read_bytes() == original


def test_verification_failure(tmp_path):
    path = png(tmp_path / "损坏.png")
    data = bytearray(path.read_bytes())
    i = data.index(b"IDAT")
    length = int.from_bytes(data[i-4:i], "big")
    data[i+4:i+4+length] = bytes(length)
    struct.pack_into(">I", data, i+4+length, zlib.crc32(data[i:i+4+length]))
    path.write_bytes(data)
    result = run("--inplace", path)
    assert result.returncode != 0 and "Traceback" not in result.stderr
    assert path.read_bytes() == data
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("chunk", [b"VP8X" + bytes(4), b"ANMF" + bytes(4), b"VP8 " + b"\1\0\0\0x"])
def test_bad_webp(tmp_path, chunk):
    path = tmp_path / "坏.webp"
    data = b"RIFF" + struct.pack("<I", 4 + len(chunk)) + b"WEBP" + chunk
    path.write_bytes(data)
    result = run("--inplace", path)
    assert result.returncode != 0 and "Traceback" not in result.stderr
    assert path.read_bytes() == data


@pytest.fixture
def video(tmp_path):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("视频解码验证需要 FFmpeg 和 ffprobe")
    path = tmp_path / "视频 样例.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=96x64:d=1:r=10",
                    "-c:v", "libx264", "-threads", "2", "-metadata", "AIGC=remove",
                    "-metadata", "title=保留", "-movflags", "+use_metadata_tags+faststart",
                    path], check=True)
    data = path.read_bytes()
    assert b"x264 -" in data
    path.write_bytes(data.replace(b"x264 -", b"bvc0ot"))
    return path


def test_mp4(video):
    def digest(path):
        return subprocess.check_output(["ffmpeg", "-v", "error", "-threads", "2",
                                        "-i", path, "-f", "hash", "-"])

    before = video.read_bytes()
    result = run(video, video=True)
    assert result.returncode == 0, result.stderr
    dst = video.with_stem(video.stem + "_clean")
    output = dst.read_bytes()
    assert b"bvc0ot" not in output
    tags = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format_tags", dst])
    assert "title=保留".encode() in tags and b"AIGC" not in tags and b"encoder" not in tags
    assert digest(video) == digest(dst)
    assert run(video, video=True).returncode != 0
    assert dst.read_bytes() == output and video.read_bytes() == before


@pytest.mark.parametrize("data", [b"", b"\x00\x00\x00\x08moof", b"\x00\x00\x00\x20moov"])
def test_invalid_mp4(tmp_path, data):
    path = tmp_path / "坏.mp4"
    path.write_bytes(data)
    result = run(path, video=True)
    assert result.returncode != 0 and "Traceback" not in result.stderr
    assert not (tmp_path / "坏_clean.mp4").exists()
    assert path.read_bytes() == data


def test_invalid_chunk_offset(video):
    data = bytearray(video.read_bytes().replace(b"bvc0ot", b"x264 -"))
    struct.pack_into(">I", data, data.index(b"stco") + 12, 1)
    video.write_bytes(data)
    result = run(video, video=True)
    assert result.returncode != 0 and "偏移" in result.stderr
    assert not video.with_stem(video.stem + "_clean").exists()
    assert video.read_bytes() == data


@pytest.mark.skipif(sys.platform == "win32", reason="仅检查 POSIX 权限")
def test_permissions(tmp_path):
    path = png(tmp_path / "共享.png")
    path.chmod(0o640)
    result = run("--inplace", path)
    assert result.returncode == 0
    assert path.stat().st_mode & 0o777 == 0o640


def test_animation_memory(tmp_path):
    import tracemalloc

    from strip_metadata import process

    src = tmp_path / "动画.png"
    frames = [Image.new("RGB", (256, 256), (v, 0, 0)) for v in range(32)]
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("Comment", "逐帧比对")
    frames[0].save(src, save_all=True, append_images=frames[1:], pnginfo=metadata)
    tracemalloc.start()
    try:
        process(src, tmp_path / "结果.png", False, False)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 8 * 1024 * 1024


def test_single_file_directory(tmp_path):
    src = tmp_path / "仅一张"
    png(src / "原图.png")
    dst = tmp_path / "新目录"
    result = run("-r", src, "-o", dst)
    assert result.returncode == 0
    assert (dst / "原图_clean.png").is_file()


@pytest.mark.skipif(sys.platform == "win32", reason="使用 POSIX 的进程文件大小上限")
def test_write_failure(video):
    dst = video.with_stem(video.stem + "_clean")
    before = video.read_bytes()
    script = Path(__file__).with_name("remove_aigc.py")
    code = ("import resource,runpy,signal,sys; "
            "signal.signal(signal.SIGXFSZ, signal.SIG_IGN); "
            "resource.setrlimit(resource.RLIMIT_FSIZE, (256, 256)); "
            "sys.argv.pop(0); runpy.run_path(sys.argv[0], run_name='__main__')")
    result = subprocess.run([sys.executable, "-c", code, script, video],
                            capture_output=True, timeout=10)
    assert result.returncode != 0
    assert video.read_bytes() == before
    assert not dst.exists()
