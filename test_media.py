import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image, PngImagePlugin


def run(*args, video=False):
    script = "remove_aigc.py" if video else "strip_metadata.py"
    return subprocess.run([sys.executable, Path(__file__).with_name(script), *args],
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
