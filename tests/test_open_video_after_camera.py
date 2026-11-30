"""The video opens once its camera is open, at the size the camera really sends."""

import importlib
import os
import sys
import threading
import time
import types

import imageio
import numpy as np
import pytest

from campy.cameras import unicam

CAMERA_SIZE = (64, 48) # what the camera sends (width, height); the config asks for 320x240
FRAMES = 30

CONFIG = """
videoFolder: "{folder}"
videoFilename: "0.mp4"
frameRate: 30
recTimeInSec: 1
numCams: 1
cameraMake: "fake"
frameWidth: 320
frameHeight: 240
pixelFormatInput: "rgb24"
pixelFormatOutput: "yuv420p"
gpuID: -1
codec: "h264"
quality: 17
"""


def Frame():
	# A smooth picture, so that a scrambled video is easy to tell from a right one
	w, h = CAMERA_SIZE
	x, y = np.meshgrid(np.linspace(0, 255, w), np.linspace(0, 255, h))
	return np.stack([x, y, np.full_like(x, 128)], axis=2).astype(np.uint8)


def FakeCameraModule(fail=False):
	"""
	A camera that, like a Basler (its cameraSettings .pfs file) or an emulated
	camera (its clip), sets its frame size only as it opens, and takes a moment
	to open.
	"""
	cam = types.ModuleType("fakecam")
	cam.LoadSystem = lambda params: "fake"
	cam.GetDeviceList = lambda system: ["fake0"]
	cam.GetSerialNumber = lambda device: "0"
	cam.LoadDevice = lambda systems, params, cam_params: cam_params

	def OpenCamera(cam_params):
		time.sleep(0.3)
		if fail:
			raise RuntimeError("no camera answered")
		cam_params["frameWidth"], cam_params["frameHeight"] = CAMERA_SIZE
		cam_params["cameraModel"] = "Fake"
		return "camera", cam_params

	cam.OpenCamera = OpenCamera
	cam.StartGrabbing = lambda camera: True
	cam.GrabFrame = lambda camera, n: (n, Frame())
	cam.GetImageArray = lambda grab: grab[1]
	cam.GetTimeStamp = lambda grab: grab[0] / 30.0
	cam.DisplayImage = lambda cam_params, dispQueue, grab: None
	cam.ReleaseFrame = lambda grab: None
	cam.CloseCamera = lambda cam_params, camera: None
	cam.CloseSystem = lambda system, devices: None
	return cam


@pytest.fixture
def acquire(monkeypatch, tmp_path):
	"""campy's own per-camera process (AcquireOneCamera), run here with a fake camera"""
	errors = []
	monkeypatch.setattr(threading, "excepthook", lambda args: errors.append(args.exc_value))
	monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
	monkeypatch.delenv("IMAGEIO_FFMPEG_EXE", raising=False)
	config = tmp_path / "config.yaml"
	config.write_text(CONFIG.format(folder=(tmp_path / "videos").as_posix()))
	monkeypatch.setattr(sys, "argv", ["campy-acquire", str(config)])

	def run(fail=False):
		monkeypatch.setattr(unicam, "ImportCam", lambda make: FakeCameraModule(fail))
		monkeypatch.delitem(sys.modules, "campy.campy", raising=False)
		campy = importlib.import_module("campy.campy") # opens the (fake) camera systems
		monkeypatch.setattr(campy.display, "DisplayFrames", lambda cam_params, dispQueue: None)
		campy.AcquireOneCamera(0)
		time.sleep(0.2) # let the camera thread finish
		return tmp_path / "videos" / "Camera0" / "0.mp4", errors

	yield run
	sys.modules.pop("campy.campy", None)


def test_video_is_the_size_the_camera_sends(acquire, capsys):
	video, errors = acquire()
	assert errors == []
	reader = imageio.get_reader(str(video))
	assert tuple(reader.get_meta_data()["size"]) == CAMERA_SIZE
	frames = [f for f in reader]
	assert len(frames) == FRAMES
	assert np.abs(frames[0].astype(int) - Frame().astype(int)).mean() < 6
	assert "Camera0: video size 64x48, the size the camera sends (frameWidth x frameHeight is 320x240)." in capsys.readouterr().out


def test_a_camera_that_fails_to_open_ends_cleanly(acquire, capsys):
	video, errors = acquire(fail=True)
	assert errors == [] # it raised UnboundLocalError in the camera thread
	assert not video.exists()
	assert "No video for Camera0: its camera did not open." in capsys.readouterr().out


# ------------------------------------------------------------------ FLIR

class IntNode:
	def __init__(self, value, highest):
		self.value, self.highest = value, highest

	def GetValue(self):
		return self.value

	def GetMax(self):
		return self.highest

	def SetValue(self, value):
		if value > self.highest:
			raise RuntimeError("OutOfRangeException")
		self.value = value


class FakeFlirCamera:
	# A Blackfly S BFS-U3-13Y3M: 1280x1024 at most
	def __init__(self):
		self.Width, self.Height = IntNode(1280, 1280), IntNode(1024, 1024)
		self.nodes = {"Width": self.Width, "Height": self.Height,
			"OffsetX": IntNode(0, 1280), "OffsetY": IntNode(0, 1024)}

	def Init(self):
		pass

	def GetNodeMap(self):
		return self

	def GetTLDeviceNodeMap(self):
		return self

	def GetNode(self, name):
		return self.nodes.get(name)


@pytest.fixture
def flir(monkeypatch):
	spin = types.ModuleType("PySpin")
	spin.CIntegerPtr = spin.CStringPtr = lambda node: node
	spin.IsAvailable = spin.IsReadable = spin.IsWritable = lambda node: node is not None
	monkeypatch.setitem(sys.modules, "PySpin", spin)
	monkeypatch.delitem(sys.modules, "campy.cameras.flir", raising=False)
	module = importlib.import_module("campy.cameras.flir")
	# Only the frame size, of everything LoadSettings sets
	monkeypatch.setattr(module, "LoadSettings",
		lambda camera, cam: module.ConfigureFrameHeight(camera, module.ConfigureFrameWidth(camera, cam)))
	yield module
	sys.modules.pop("campy.cameras.flir", None)


@pytest.mark.parametrize("asked, sent", [
	((1000, 1024), (1008, 1024)), # rounded up to a multiple of 16
	((1280, 1100), (1280, 1024)), # taller than the sensor: refused, the camera keeps its height
	])
def test_flir_reports_the_size_it_sends(flir, asked, sent):
	camera = FakeFlirCamera()
	cam_params = {"cameraName": "Camera0", "camera": camera, "cameraSelection": 0, "cameraDebug": False,
		"frameWidth": asked[0], "frameHeight": asked[1]}
	camera, cam_params = flir.OpenCamera(cam_params)
	assert (camera.Width.GetValue(), camera.Height.GetValue()) == sent
	assert (cam_params["frameWidth"], cam_params["frameHeight"]) == sent
