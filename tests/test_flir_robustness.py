"""FLIR camera fixes, tested against stand-ins for PySpin and the camera (no camera or Spinnaker needed).

Run with: python -m pytest tests
"""

import importlib
import logging
import os
import sys
import threading
import types
from collections import deque

import numpy as np
import pytest


class SpinError(Exception):
	# PySpin.SpinnakerException: carries Spinnaker's error code
	def __init__(self, message, errorcode=-1001):
		super().__init__(message)
		self.errorcode = errorcode


def FakePySpin():
	spin = types.ModuleType("PySpin")
	for kind in ("CBooleanPtr", "CFloatPtr", "CIntegerPtr", "CEnumerationPtr", "CEnumEntryPtr", "CCommandPtr",
			"CStringPtr"):
		setattr(spin, kind, lambda node: node)
	spin.IsAvailable = lambda node: node is not None and getattr(node, "available", True)
	spin.IsReadable = lambda node: node is not None and getattr(node, "available", True)
	spin.IsWritable = lambda node: node is not None and getattr(node, "available", True) and node.writable()
	spin.SpinnakerException = SpinError
	spin.RW = "RW"
	spin.AcquisitionMode_Continuous = "Continuous"
	spin.BalanceWhiteAuto_Off = "Off"
	for name in ("Mono8", "RGB8Packed", "BayerRG8", "BayerBG8", "Mono16"):
		setattr(spin, "PixelFormat_" + name, name)
	return spin


@pytest.fixture
def flir(monkeypatch):
	monkeypatch.setitem(sys.modules, "PySpin", FakePySpin())
	monkeypatch.delitem(sys.modules, "campy.cameras.flir", raising=False)
	module = importlib.import_module("campy.cameras.flir")
	yield module
	sys.modules.pop("campy.cameras.flir", None)


def params(**values):
	p = {"cameraName": "Camera0", "cameraDebug": False, "pixelFormatInput": "gray", "cameraTrigger": "None",
		"frameWidth": 1280, "frameHeight": 1024, "bufferSize": 100, "bufferMode": "OldestFirst"}
	p.update(values)
	return p


class Value:
	# A QuickSpin or nodemap node that records what is set on it
	def __init__(self, value=None, available=True, writable=True):
		self.value, self.available, self.can_write, self.set = value, available, writable, []

	def writable(self):
		return self.can_write

	def GetAccessMode(self):
		return "RW"

	def SetValue(self, value):
		if not self.writable():
			raise SpinError("AccessException: node is not writable")
		self.set.append(value)
		self.value = value

	def GetValue(self):
		return self.value


# ------------------------------------------------------------------ pixel format, StartGrabbing

class PixelCamera:
	def __init__(self):
		self.PixelFormat, self.IspEnable = Value(), Value()

	def BeginAcquisition(self):
		raise RuntimeError("not a SpinnakerException")


@pytest.mark.parametrize("pixel_format, expected", [
	("gray", "Mono8"), ("rgb24", "RGB8Packed"), ("bayer_rggb8", "BayerRG8")])
def test_the_pixel_formats_campy_sets(flir, pixel_format, expected, capsys):
	camera = PixelCamera()
	flir.ConfigurePixelFormat(camera, params(pixelFormatInput=pixel_format))
	assert camera.PixelFormat.set == [expected]
	assert capsys.readouterr().out == ""


@pytest.mark.parametrize("pixel_format", ["gray16le", "Mono16", "yuv420p"])
def test_any_other_pixel_format_is_said_and_left(flir, pixel_format, capsys, caplog):
	# The lookup for any other name was an eval of a call never closed: it
	# always failed, with only a logged SyntaxError to say so
	camera = PixelCamera()
	with caplog.at_level(logging.ERROR):
		flir.ConfigurePixelFormat(camera, params(pixelFormatInput=pixel_format))
	assert camera.PixelFormat.set == []
	out = capsys.readouterr().out
	assert 'not "{}". The camera keeps its own pixel format.'.format(pixel_format) in out
	assert caplog.text == ""


def test_start_grabbing_reports_an_error_that_is_not_spinnaker_s(flir, capsys):
	# ".foramt" turned this into an AttributeError
	assert flir.StartGrabbing(PixelCamera()) is False
	assert "not a SpinnakerException" in capsys.readouterr().out


# ------------------------------------------------------------------ white balance

class SettingsCamera:
	def __init__(self, colour):
		self.AcquisitionMode = Value()
		self.BalanceWhiteAuto = Value("Continuous", available=colour)
		self.nodes = {"BalanceWhiteAuto": self.BalanceWhiteAuto}

	def GetNodeMap(self):
		return self

	def GetNode(self, name):
		return self.nodes.get(name)


@pytest.fixture
def settings_only(flir, monkeypatch):
	# ConfigureCustomImageSettings' own steps only: the rest are tested apart
	for step in ("ConfigureFrameWidth", "ConfigureFrameHeight", "ConfigurePixelFormat", "ConfigureExposure",
			"ConfigureGain", "ConfigureGamma", "ConfigureBuffer", "ConfigureChunkData"):
		monkeypatch.setattr(flir, step, lambda camera, cam_params: cam_params)
	return flir


def test_a_mono_camera_has_no_white_balance_message(settings_only, capsys):
	# A mono Blackfly S has the node, but it is not available: setting it raised,
	# and every mono camera printed "Could not set white balance"
	camera = SettingsCamera(colour=False)
	cam = settings_only.ConfigureCustomImageSettings(camera, params())
	assert capsys.readouterr().out == ""
	assert camera.BalanceWhiteAuto.set == [] and cam["settingsConfig"]


def test_a_colour_camera_s_white_balance_is_turned_off(settings_only, capsys):
	camera = SettingsCamera(colour=True)
	settings_only.ConfigureCustomImageSettings(camera, params())
	assert camera.BalanceWhiteAuto.set == ["Off"]
	assert capsys.readouterr().out == ""


def test_a_colour_camera_that_refuses_says_why(settings_only, capsys):
	camera = SettingsCamera(colour=True)
	camera.BalanceWhiteAuto.can_write = False
	settings_only.ConfigureCustomImageSettings(camera, params())
	assert "Camera0: could not set white balance: AccessException" in capsys.readouterr().out


# ------------------------------------------------------------------ frame size

class Axis:
	# One axis of a 1280x1024 Blackfly S: the size can go no further than the
	# sensor's edge from the offset, and the offset no further than the edge
	# from the size. Sizes step by 16, offsets by 4.
	def __init__(self, sensor, size, offset):
		self.sensor, self.size, self.offset, self.size_writable = sensor, size, offset, True


class Bounded:
	def __init__(self, get, put, lowest, highest, step, writable=lambda: True):
		self.get, self.put, self.lowest, self.highest, self.step, self.can_write = \
			get, put, lowest, highest, step, writable

	def writable(self):
		return self.can_write()

	def GetValue(self):
		return self.get()

	def SetValue(self, value):
		if not self.writable():
			raise SpinError("AccessException: node is not writable")
		if value > self.highest():
			raise SpinError("OutOfRangeException= Value = {} must be equal or smaller than Max = {}.".format(
				value, self.highest()))
		if value < self.lowest() or (value - self.lowest()) % self.step:
			raise SpinError("OutOfRangeException= Value = {}".format(value))
		self.put(value)

	def GetMin(self):
		return self.lowest()

	def GetMax(self):
		return self.highest()


class FrameCamera:
	def __init__(self, width=1280, height=1024, offset_x=0, offset_y=0):
		self.x, self.y = Axis(1280, width, offset_x), Axis(1024, height, offset_y)
		self.nodes = {}
		for size, offset, axis in (("Width", "OffsetX", self.x), ("Height", "OffsetY", self.y)):
			self.nodes[size] = Bounded(lambda a=axis: a.size, lambda v, a=axis: setattr(a, "size", v),
				lambda: 16, lambda a=axis: a.sensor - a.offset, 16, writable=lambda a=axis: a.size_writable)
			self.nodes[offset] = Bounded(lambda a=axis: a.offset, lambda v, a=axis: setattr(a, "offset", v),
				lambda: 0, lambda a=axis: a.sensor - a.size, 4)

	def frame(self):
		return self.x.size, self.y.size, self.x.offset, self.y.offset

	def GetNodeMap(self):
		return self

	def GetNode(self, name):
		return self.nodes.get(name)


def set_frame(flir, camera, width, height):
	return flir.ConfigureFrameHeight(camera, flir.ConfigureFrameWidth(camera, params(frameWidth=width,
		frameHeight=height)))


# What a centred 640x512 run leaves on the camera
LEFT_BY_A_SMALLER_RUN = dict(width=640, height=512, offset_x=320, offset_y=256)


def test_full_frame_after_a_smaller_centred_one(flir, caplog):
	# It was refused ("Max = 960"): the camera kept 640x512 and the video,
	# written as 1280x1024, came out scrambled
	camera = FrameCamera(**LEFT_BY_A_SMALLER_RUN)
	with caplog.at_level(logging.ERROR):
		set_frame(flir, camera, 1280, 1024)
	assert camera.frame() == (1280, 1024, 0, 0)
	assert caplog.text == ""


@pytest.mark.parametrize("left", [{}, LEFT_BY_A_SMALLER_RUN, dict(width=1024, height=768, offset_x=256, offset_y=0)])
@pytest.mark.parametrize("asked, frame", [
	((640, 512), (640, 512, 320, 256)),
	((800, 600), (800, 608, 240, 208)), # height rounded up to 16
	((1280, 1024), (1280, 1024, 0, 0)),
	])
def test_a_frame_is_centred_whatever_was_left(flir, left, asked, frame):
	camera = FrameCamera(**left)
	cam = set_frame(flir, camera, *asked)
	assert camera.frame() == frame
	assert (cam["frameWidth"], cam["frameHeight"]) == frame[:2]


def test_a_frame_that_cannot_be_resized_is_not_moved(flir):
	camera = FrameCamera(**LEFT_BY_A_SMALLER_RUN)
	camera.x.size_writable = camera.y.size_writable = False
	set_frame(flir, camera, 640, 512)
	assert camera.frame() == (640, 512, 320, 256)


# ------------------------------------------------------------------ an acquisition a killed run left running

class Command:
	def __init__(self, run):
		self.run = run

	def writable(self):
		return True

	def Execute(self):
		self.run()


class AcquiringCamera:
	# A camera another process left acquiring: PixelFormat, Width and Height are
	# read only until its acquisition stops
	def __init__(self, acquiring, stop_works=True, begin_end_works=True):
		self.acquiring, self.calls = acquiring, []
		self.stop_works, self.begin_end_works = stop_works, begin_end_works
		self.nodes = {name: Value(available=True) for name in ("PixelFormat", "Width", "Height")}
		for node in self.nodes.values():
			node.writable = lambda: not self.acquiring
		self.nodes["AcquisitionStop"] = Command(self.stop)

	def stop(self):
		self.calls.append("AcquisitionStop")
		if self.stop_works:
			self.acquiring = False

	def GetNodeMap(self):
		return self

	def GetNode(self, name):
		return self.nodes.get(name)

	def BeginAcquisition(self):
		self.calls.append("BeginAcquisition")

	def EndAcquisition(self):
		self.calls.append("EndAcquisition")
		if self.begin_end_works:
			self.acquiring = False


def test_a_camera_not_acquiring_is_left_alone(flir, capsys):
	camera = AcquiringCamera(acquiring=False)
	flir.RecoverAcquisition(camera, params())
	assert camera.calls == [] and capsys.readouterr().out == ""


def test_an_acquisition_left_running_is_stopped(flir, capsys):
	camera = AcquiringCamera(acquiring=True)
	flir.RecoverAcquisition(camera, params())
	assert camera.calls == ["AcquisitionStop"] and not camera.acquiring
	assert "Camera0: still acquiring from a run that did not close it. Stopped it" in capsys.readouterr().out


def test_spinnaker_s_own_start_and_stop_where_the_command_does_not(flir, capsys):
	camera = AcquiringCamera(acquiring=True, stop_works=False)
	flir.RecoverAcquisition(camera, params())
	assert camera.calls == ["AcquisitionStop", "BeginAcquisition", "EndAcquisition"] and not camera.acquiring
	assert "Stopped it" in capsys.readouterr().out


def test_a_camera_that_stays_locked_says_to_replug_it(flir, capsys):
	camera = AcquiringCamera(acquiring=True, stop_works=False, begin_end_works=False)
	flir.RecoverAcquisition(camera, params())
	assert "Unplug it and plug it back in." in capsys.readouterr().out


def test_open_stops_it_before_setting_anything(flir, monkeypatch):
	camera = AcquiringCamera(acquiring=True)
	seen = []
	monkeypatch.setattr(flir, "ConfigureTrigger", lambda camera, cam_params: seen.append(camera.acquiring) or cam_params)
	monkeypatch.setattr(flir, "ConfigureCustomImageSettings", lambda camera, cam_params: cam_params)
	flir.LoadSettings(camera, params())
	assert seen == [False]


# ------------------------------------------------------------------ grabbing, closing

class Image:
	def __init__(self, incomplete=False, number=1):
		self.incomplete, self.number, self.released = incomplete, number, False

	def IsIncomplete(self):
		return self.incomplete

	def GetImageStatus(self):
		return 3

	def Release(self):
		self.released = True

	def GetNDArray(self):
		return np.zeros((4, 4), np.uint8)

	def GetChunkData(self):
		return types.SimpleNamespace(GetTimestamp=lambda: self.number * 10_000_000)


class GrabCamera:
	# Sends images, then fails as told: an error code, or IsValid False
	def __init__(self, images, then=None, valid=True, end_fails=False):
		self.images, self.then, self.valid, self.end_fails = list(images), then, valid, end_fails
		self.calls = []

	def GetNextImage(self, timeout):
		if self.images:
			return self.images.pop(0)
		raise self.then

	def BeginAcquisition(self):
		self.calls.append("BeginAcquisition")

	def IsValid(self):
		return self.valid

	def EndAcquisition(self):
		self.calls.append("EndAcquisition")
		if self.end_fails:
			raise SpinError("Camera is not started.", -1002)

	def DeInit(self):
		self.calls.append("DeInit")


def test_an_incomplete_image_is_released(flir):
	# It was never released, so the camera lost one buffer each time
	image = Image(incomplete=True)
	with pytest.raises(flir.ImageNotCompleteException):
		flir.GrabFrame(GrabCamera([image]), 0)
	assert image.released


@pytest.mark.parametrize("camera", [
	GrabCamera([], then=SpinError("Camera has been removed from the list and is no longer valid.", -1024)),
	GrabCamera([], then=SpinError("Failed waiting for EventData on NEW_BUFFER_DATA event.", -1011), valid=False),
	], ids=["error -1024", "IsValid False"])
def test_an_unplugged_camera_is_lost(flir, camera):
	with pytest.raises(flir.unicam.CameraLost):
		flir.GrabFrame(camera, 0)


def test_a_timeout_is_not_a_lost_camera(flir):
	# A triggered camera waits for its first trigger this way, for as long as that takes
	camera = GrabCamera([], then=SpinError("Failed waiting for EventData on NEW_BUFFER_DATA event.", -1011))
	with pytest.raises(SpinError):
		flir.GrabFrame(camera, 0)


def test_close_camera_says_what_fails_and_goes_on(flir, capsys):
	# It re-raised, so the camera process never saved metadata or stopped the writer
	camera = GrabCamera([], end_fails=True)
	flir.CloseCamera(params(), camera)
	assert camera.calls == ["EndAcquisition", "DeInit"]
	assert "Camera0: EndAcquisition failed as it closed: Camera is not started." in capsys.readouterr().out


def grab_params(tmp_path, frames):
	os.makedirs(tmp_path / "Camera0")
	return params(cameraMake="flir", cameraModel="BFS-U3-13Y3M", cameraSerialNo="12345678", videoFolder=str(tmp_path),
		displayFrameRate=0, frameRate=100, recTimeInSec=frames / 100, chunkLengthInSec=1000)


def run_grab(flir, monkeypatch, camera, cam_params, timeout=5):
	# unicam.GrabFrames on the camera; stopped from outside if it has not
	# ended by itself after timeout s
	monkeypatch.setattr(flir, "OpenCamera", lambda cam_params: (camera, cam_params))
	writeQueue, dispQueue, stopReadQueue, stopWriteQueue = deque(), deque([], 2), deque([], 1), deque([], 1)
	errors = []

	def grab():
		try:
			flir.unicam.GrabFrames(cam_params, writeQueue, dispQueue, stopReadQueue, stopWriteQueue)
		except Exception as e:
			errors.append(e)

	thread = threading.Thread(target=grab, daemon=True)
	thread.start()
	thread.join(timeout)
	ended = not thread.is_alive()
	stopReadQueue.append("STOP")
	thread.join(5)
	return ended, writeQueue, stopWriteQueue, errors


def test_an_unplugged_camera_ends_its_recording(flir, monkeypatch, tmp_path, capsys):
	# It was retried every 50 ms until Ctrl-C. Now its recording ends, its
	# metadata is saved and its writer told to stop.
	camera = GrabCamera([Image(number=n) for n in (1, 2, 3)], end_fails=True,
		then=SpinError("Camera has been removed from the list and is no longer valid.", -1024))
	ended, writeQueue, stopWriteQueue, errors = run_grab(flir, monkeypatch, camera, grab_params(tmp_path, 100))
	assert ended and not errors
	assert len(writeQueue) == 3 and list(stopWriteQueue) == ["STOP"]
	assert np.load(tmp_path / "Camera0" / "frametimes.npy").shape == (2, 3)
	assert "Stopped recording after frame 3." in capsys.readouterr().out


def test_a_camera_that_fails_to_close_still_saves_and_stops_its_writer(flir, monkeypatch, tmp_path):
	camera = GrabCamera([Image(number=n) for n in (1, 2, 3)], end_fails=True)
	ended, writeQueue, stopWriteQueue, errors = run_grab(flir, monkeypatch, camera, grab_params(tmp_path, 3))
	assert ended and not errors
	assert list(stopWriteQueue) == ["STOP"]
	assert os.path.isfile(tmp_path / "Camera0" / "metadata.csv")


# ------------------------------------------------------------------ buffer

class Entry:
	def __init__(self, name, value):
		self.name, self.value = name, value

	def GetValue(self):
		return self.value

	def GetDisplayName(self):
		return self.name


class Enumeration(Value):
	def __init__(self, entries, current):
		super().__init__(current)
		self.entries = {name: Entry(name, value) for name, value in entries.items()}

	def GetEntryByName(self, name):
		return self.entries.get(name)

	def GetCurrentEntry(self):
		return next(e for e in self.entries.values() if e.value == self.value)

	def SetIntValue(self, value):
		self.SetValue(value)


class BufferCamera:
	def __init__(self):
		self.stream = {
			"StreamBufferHandlingMode": Enumeration({"OldestFirst": 0, "OldestFirstOverwrite": 1, "NewestOnly": 3,
				"NewestFirst": 2}, 0),
			"StreamBufferCountMode": Enumeration({"Manual": 0, "Auto": 1}, 1),
			"StreamBufferCountManual": Value(10),
			}

	def GetTLStreamNodeMap(self):
		return types.SimpleNamespace(GetNode=self.stream.get)


def test_metadata_records_the_buffer_count_set(flir):
	# It recorded the "Manual" entry's value: bufferSize 0 in every metadata.csv
	camera = BufferCamera()
	cam = flir.ConfigureBuffer(camera, params(bufferSize=250, bufferMode="NewestOnly"))
	assert camera.stream["StreamBufferCountManual"].value == 250
	assert cam["bufferSize"] == 250 and cam["bufferMode"] == "NewestOnly"
