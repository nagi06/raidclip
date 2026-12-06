import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from raidclip import ffmpeg_tools as ft  # noqa: E402

FFMPEG = ft.find_binary("ffmpeg")
pytestmark = pytest.mark.skipif(FFMPEG is None, reason="ffmpeg がありません")


def test_parse_time():
    assert ft.parse_time("83.5") == 83.5
    assert ft.parse_time("1:23.5") == 83.5
    assert ft.parse_time("0:01:23") == 83
    with pytest.raises(ValueError):
        ft.parse_time("a:b")


def test_fmt_time():
    assert ft.fmt_time(83.5) == "00:01:23.500"
    assert ft.fmt_time(3600) == "01:00:00.000"


def test_parse_progress_line():
    assert ft.parse_progress_line("out_time_us=1500000") == 1.5
    assert ft.parse_progress_line("out_time=00:00:02.500000") == 2.5
    assert ft.parse_progress_line("frame=12") is None


def test_plan_fit_scales_down_when_bitrate_low():
    p = ft.plan_fit(10, 120, 1080, "x")  # 10MB に 2 分 → 約 650kbps
    assert p.scale_height == 480
    p = ft.plan_fit(500, 60, 1080, "x")
    assert p.scale_height is None
    with pytest.raises(ValueError):
        ft.plan_fit(10, 3600, 1080, "x")


@pytest.fixture(scope="module")
def sample(tmp_path_factory):
    d = tmp_path_factory.mktemp("v")
    src = d / "src.mp4"
    subprocess.run(
        [FFMPEG, "-hide_banner", "-y",
         "-f", "lavfi", "-i", "testsrc=size=640x360:rate=30",
         "-f", "lavfi", "-i", "sine=frequency=440",
         "-t", "6", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
         "-c:a", "aac", str(src)],
        check=True, capture_output=True,
    )
    return src


def _run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-2000:]
    assert "out_time" in r.stdout
    return r


def test_probe(sample):
    info = ft.probe(str(sample))
    assert 5.5 < info.duration < 6.5
    assert (info.width, info.height) == (640, 360)


def test_copy_cut(sample, tmp_path):
    dst = tmp_path / "copy.mp4"
    _run(ft.build_copy_cmd(FFMPEG, str(sample), str(dst), 1.0, 4.0))
    info = ft.probe(str(dst))
    assert 2.0 < info.duration < 4.5  # キーフレーム単位なので幅を持たせる


def test_accurate_cut(sample, tmp_path):
    dst = tmp_path / "acc.mp4"
    _run(ft.build_accurate_cmd(FFMPEG, str(sample), str(dst), 1.0, 4.0))
    info = ft.probe(str(dst))
    assert 2.8 < info.duration < 3.2


def test_fit_cut(sample, tmp_path):
    dst = tmp_path / "fit.mp4"
    plan = ft.plan_fit(0.5, 5.0, 360, str(tmp_path / "log"))
    for cmd in ft.build_fit_cmds(FFMPEG, str(sample), str(dst), 0.0, 5.0, plan):
        _run(cmd)
    assert os.path.getsize(dst) <= 0.5 * 1024 * 1024
    info = ft.probe(str(dst))
    assert 4.8 < info.duration < 5.2


def test_default_output_path(tmp_path):
    src = tmp_path / "raid.mp4"
    src.write_bytes(b"")
    assert ft.default_output_path(str(src)).endswith("raid_clip.mp4")
    (tmp_path / "raid_clip.mp4").write_bytes(b"")
    assert ft.default_output_path(str(src)).endswith("raid_clip2.mp4")


def test_extract_frame(sample, tmp_path):
    dst = tmp_path / "f.png"
    ft.extract_frame(FFMPEG, str(sample), str(dst), 2.0)
    assert dst.stat().st_size > 1000
    with open(dst, "rb") as f:
        assert f.read(8) == b"\x89PNG\r\n\x1a\n"


def test_frame_cmd_caps_width():
    cmd = ft.build_frame_cmd("ffmpeg", "a.mp4", "b.png", 1.0, max_width=1920)
    assert "scale=min(iw\\,1920):-2" in cmd


def test_bottom_hide_filter():
    assert ft.bottom_hide_filter(0) is None
    assert ft.bottom_hide_filter(48, "crop") == "crop=iw:floor((ih-48)/2)*2:0:0"
    assert ft.bottom_hide_filter(48, "fill").startswith("drawbox=x=0:y=ih-48")
    with pytest.raises(ValueError):
        ft.bottom_hide_filter(48, "blur")
    assert ft.hidden_height(1080, 48, "crop") == 1032
    assert ft.hidden_height(1080, 47, "crop") == 1032  # 偶数に丸める
    assert ft.hidden_height(1080, 48, "fill") == 1080


def _bottom_is_black(path, tmp_path, rows=30):
    """最終行付近が真っ黒かどうかを、下端だけ切り出した 1 フレームで調べる。"""
    raw = tmp_path / "bottom.gray"
    subprocess.run(
        [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-ss", "1", "-i", str(path),
         "-frames:v", "1", "-vf", f"crop=iw:{rows}:0:ih-{rows},format=gray",
         "-f", "rawvideo", str(raw)],
        check=True, capture_output=True,
    )
    data = raw.read_bytes()
    return max(data) < 40


def test_accurate_cut_crops_bottom(sample, tmp_path):
    dst = tmp_path / "crop.mp4"
    vf = ft.bottom_hide_filter(41, "crop")
    _run(ft.build_accurate_cmd(FFMPEG, str(sample), str(dst), 1.0, 4.0, vf=vf))
    info = ft.probe(str(dst))
    assert (info.width, info.height) == (640, 318)
    assert info.audio_codec == "aac"


def test_accurate_cut_fills_bottom(sample, tmp_path):
    dst = tmp_path / "fill.mp4"
    assert not _bottom_is_black(sample, tmp_path)
    vf = ft.bottom_hide_filter(40, "fill")
    _run(ft.build_accurate_cmd(FFMPEG, str(sample), str(dst), 1.0, 4.0, vf=vf))
    info = ft.probe(str(dst))
    assert (info.width, info.height) == (640, 360)
    assert _bottom_is_black(dst, tmp_path)


def test_fit_cut_with_hide_and_scale(sample, tmp_path):
    dst = tmp_path / "fit_hide.mp4"
    plan = ft.plan_fit(0.5, 5.0, 360, str(tmp_path / "log2"))
    plan.scale_height = 240
    vf = ft.bottom_hide_filter(40, "crop")
    cmds = ft.build_fit_cmds(FFMPEG, str(sample), str(dst), 0.0, 5.0, plan, vf=vf)
    assert "crop=iw:floor((ih-40)/2)*2:0:0,scale=-2:240" in cmds[0]
    for cmd in cmds:
        _run(cmd)
    assert ft.probe(str(dst)).height == 240


def test_frame_cmd_with_filter():
    cmd = ft.build_frame_cmd("ffmpeg", "a.mp4", "b.png", 1.0, vf="crop=iw:100:0:0")
    assert "crop=iw:100:0:0,scale=min(iw\\,1920):-2" in cmd
