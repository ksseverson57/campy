"""FLIR Bayer colours: ffmpeg reads a FLIR camera's frames in the pattern the camera sends.

Run with: python -m pytest tests
"""

import importlib
import sys
import types

import pytest

from campy import writer


class Value:
	def __init__(self):
		self.set = []

	def SetValue(self, value):
		self.set.append(value)


def FakePySpin():
	spin = types.ModuleType("PySpin")
	spin.SpinnakerException = type("SpinnakerException", (Exception,), {})
	for name in ("Mono8", "RGB8Packed", "BayerRG8", "BayerBG8"):
		setattr(spin, "PixelFormat_" + name, name)
	return spin


@pytest.fixture
def flir(monkeypatch):
	monkeypatch.setitem(sys.modules, "PySpin", FakePySpin())
	monkeypatch.delitem(sys.modules, "campy.cameras.flir", raising=False)
	module = importlib.import_module("campy.cameras.flir")
	yield module
	sys.modules.pop("campy.cameras.flir", None)


def ffmpeg_input(monkeypatch, tmp_path, make, pixel_format):
	# The pix_fmt_in OpenWriter gives ffmpeg, and the cam_params it leaves
	seen = {}

	def write_frames(path, size, **kwargs):
		seen.update(kwargs)
		return types.SimpleNamespace(send=lambda frame: None)

	monkeypatch.setattr(writer, "write_frames", write_frames)
	cam_params = {"videoFolder": str(tmp_path), "cameraName": "Camera0", "videoFilename": "0.mp4",
		"pixelFormatInput": pixel_format, "pixelFormatOutput": "yuv420p", "cameraMake": make, "codec": "h264",
		"quality": 23, "preset": "None", "frameRate": 30, "gpuID": -1, "gpuMake": "nvidia", "frameWidth": 64,
		"frameHeight": 48, "ffmpegLogLevel": "quiet"}
	writer.OpenWriter(cam_params, None)
	return seen["pix_fmt_in"], cam_params


@pytest.mark.parametrize("pixel_format", ["bayer_rggb8", "bayer_bggr8"])
def test_a_flir_camera_sends_bayer_rg8(flir, pixel_format):
	camera = types.SimpleNamespace(PixelFormat=Value(), IspEnable=Value())
	flir.ConfigurePixelFormat(camera, {"cameraName": "Camera0", "cameraDebug": False, "pixelFormatInput": pixel_format})
	assert camera.PixelFormat.set == ["BayerRG8"]


def test_ffmpeg_reads_a_flir_bayer_bggr8_camera_as_rggb(monkeypatch, tmp_path):
	# It was told BGGR for frames the camera sends as RGGB: red and blue swapped
	pix_fmt_in, cam_params = ffmpeg_input(monkeypatch, tmp_path, "flir", "bayer_bggr8")
	assert pix_fmt_in == "bayer_rggb8"
	assert cam_params["pixelFormatInput"] == "bayer_bggr8" # metadata.csv keeps the config's name


@pytest.mark.parametrize("make, pixel_format", [
	("flir", "bayer_rggb8"), ("flir", "gray"), ("flir", "rgb24"), ("basler", "bayer_bggr8"), ("emu", "bayer_bggr8")])
def test_ffmpeg_is_told_the_config_s_name_otherwise(monkeypatch, tmp_path, make, pixel_format):
	pix_fmt_in, cam_params = ffmpeg_input(monkeypatch, tmp_path, make, pixel_format)
	assert pix_fmt_in == pixel_format == cam_params["pixelFormatInput"]
