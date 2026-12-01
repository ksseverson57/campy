"""Frames a FLIR camera still holds from an earlier run are not recorded as this run's first.

Stand-ins for PySpin and the camera (no camera or Spinnaker needed). The
camera process runs unicam.GrabFrames, and a stand-in for campy.Main starts
the trigger the way it does: once unicam.WaitForCameras has every camera ready.

Run with: python -m pytest tests
"""

import importlib
import os
import queue
import sys
import threading
import time
import types
from collections import deque

import numpy as np
import pytest

from campy import configurator


class SpinError(Exception):
	# PySpin.SpinnakerException: carries Spinnaker's error code
	def __init__(self, message, errorcode=-1001):
		super().__init__(message)
		self.errorcode = errorcode


TIMEOUT = SpinError("Failed waiting for EventData on NEW_BUFFER_DATA event.", -1011)


@pytest.fixture
def flir(monkeypatch):
	spin = types.ModuleType("PySpin")
	spin.SpinnakerException = SpinError
	monkeypatch.setitem(sys.modules, "PySpin", spin)
	monkeypatch.delitem(sys.modules, "campy.cameras.flir", raising=False)
	module = importlib.import_module("campy.cameras.flir")
	# Only the trigger part of the settings: the rest needs a real camera's nodes
	monkeypatch.setattr(module, "RecoverAcquisition", lambda camera, cam_params: None)
	monkeypatch.setattr(module, "ConfigureTrigger", lambda camera, cam_params: dict(cam_params,
		configTrig=str(cam_params["cameraTrigger"]).lower() != "none"))
	monkeypatch.setattr(module, "ConfigureCustomImageSettings", lambda camera, cam_params: cam_params)
	monkeypatch.setattr(module, "OpenCamera", lambda cam_params: (cam_params["camera"],
		module.LoadSettings(cam_params["camera"], cam_params)))
	yield module
	module.unicam.readyQueue = None
	sys.modules.pop("campy.cameras.flir", None)


class Image:
	def __init__(self, number):
		self.number, self.released = number, False

	def IsIncomplete(self):
		return False

	def GetNDArray(self):
		return np.full((2, 2), self.number, np.int16)

	def GetChunkData(self):
		return types.SimpleNamespace(GetTimestamp=lambda: int((self.number + 10) * 1e7))

	def Release(self):
		self.released = True


class TriggeredCamera:
	"""
	A camera in trigger mode: `held` images (from an earlier run) come as soon
	as it acquires; after that, one image per pulse, and only once the trigger
	has started. Waiting for an image that does not come times out.
	"""

	def __init__(self, leftovers=0, pulses=10):
		self.held = deque(Image(-n) for n in range(leftovers, 0, -1)) # numbered -leftovers .. -1
		self.pulses = deque(Image(n) for n in range(1, pulses + 1)) # pulse 1, 2, ...
		self.acquiring = self.triggered = False
		self.waits = [] # GetNextImage timeouts asked before the trigger started

	def BeginAcquisition(self):
		self.acquiring = True

	def GetNextImage(self, timeout):
		if not self.acquiring:
			raise SpinError("Camera is not started.", -1002)
		if self.held:
			return self.held.popleft()
		if self.triggered and self.pulses:
			return self.pulses.popleft()
		if not self.triggered:
			self.waits.append(timeout)
		time.sleep(min(timeout, 50) / 1000)
		raise TIMEOUT

	def StartTrigger(self):
		# What the first pulse finds: anything still held would come first
		self.leftovers_at_start = len(self.held)
		self.triggered = True

	def EndAcquisition(self):
		self.acquiring = False

	def DeInit(self):
		pass


def cam_params(tmp_path, camera, pulses, **kw):
	p = configurator.DefaultParams()
	p.update(cameraMake="flir", cameraNames=["Camera0"], numCams=1, n_cam=0, cameraName="Camera0",
		cameraModel="BFS-U3-13Y3M", cameraSerialNo="12345678", videoFolder=str(tmp_path), cameraTrigger="Line3",
		startArduino=True, triggerController="arduino", frameRate=100, recTimeInSec=pulses / 100,
		chunkLengthInSec=1000, displayFrameRate=0, readyTimeoutSec=5, camera=camera)
	p.update(kw)
	os.makedirs(tmp_path / "Camera0", exist_ok=True)
	return p


def record(flir, camera, params, timeout=10):
	"""
	Runs the camera process (unicam.GrabFrames) and, as campy.Main does when
	it drives the trigger, starts the trigger once WaitForCameras says every
	camera is ready (an external trigger: right away). Returns the numbers of
	the frames recorded, in order.
	"""
	ready = queue.Queue()
	flir.unicam.readyQueue = ready
	writeQueue, dispQueue, stopReadQueue, stopWriteQueue = deque(), deque([], 2), deque([], 1), deque([], 1)
	grab = threading.Thread(target=flir.unicam.GrabFrames, daemon=True,
		args=(params, writeQueue, dispQueue, stopReadQueue, stopWriteQueue))
	grab.start()
	if params["startArduino"]:
		names, missing = flir.unicam.WaitForCameras(ready, params)
		assert names == ["Camera0"] and not missing
	camera.StartTrigger()
	grab.join(timeout)
	stopReadQueue.append("STOP")
	assert not grab.is_alive()
	return [int(img[0, 0]) for img in writeQueue]


@pytest.mark.parametrize("leftovers", [1, 3])
def test_the_first_frame_recorded_is_the_first_pulse(flir, tmp_path, capsys, leftovers):
	# Without the fix the leftovers were recorded as frames 1.., and every
	# frame of this camera numbered `leftovers` ahead of the other cameras'
	camera = TriggeredCamera(leftovers=leftovers, pulses=10)
	frames = record(flir, camera, cam_params(tmp_path, camera, pulses=10))
	assert frames == list(range(1, 11))
	assert camera.leftovers_at_start == 0
	out = capsys.readouterr().out
	assert "Camera0: discarded {} frame{} it still held from an earlier run".format(
		leftovers, "" if leftovers == 1 else "s") in out
	assert out.index("discarded") < out.index("Camera0 ready to trigger.")
	assert np.load(tmp_path / "Camera0" / "frametimes.npy")[0].tolist() == list(range(1, 11))


def test_nothing_is_said_when_the_camera_holds_nothing(flir, tmp_path, capsys):
	camera = TriggeredCamera(leftovers=0, pulses=5)
	frames = record(flir, camera, cam_params(tmp_path, camera, pulses=5))
	assert frames == [1, 2, 3, 4, 5]
	assert camera.waits[0] == flir.LEFTOVER_WAIT_MS # it looked, once
	assert "discarded" not in capsys.readouterr().out


@pytest.mark.parametrize("kw", [
	dict(startArduino=False), # an external trigger may already be pulsing: its frames are real
	dict(triggerController="none"), # campy does not drive the trigger either
	dict(cameraTrigger="None"), # free-running: no pulses to number frames against
	], ids=["external trigger", "triggerController none", "free-running"])
def test_nothing_is_discarded_when_campy_does_not_start_the_trigger(flir, tmp_path, capsys, kw):
	camera = TriggeredCamera(leftovers=1, pulses=3)
	frames = record(flir, camera, cam_params(tmp_path, camera, pulses=4, **kw))
	assert frames == [-1, 1, 2, 3]
	assert flir.LEFTOVER_WAIT_MS not in camera.waits
	assert "discarded" not in capsys.readouterr().out


def test_a_camera_that_keeps_sending_is_not_drained_for_ever(flir, monkeypatch):
	# A camera whose frames never stop coming (not triggered after all) ends the drain at LEFTOVER_MOST
	monkeypatch.setattr(flir, "LEFTOVER_MOST", 7)
	camera = TriggeredCamera(leftovers=20)
	flir._discardAtStart[id(camera)] = "Camera0"
	camera.BeginAcquisition()
	assert flir.DiscardLeftovers(camera) == 7
	assert len(camera.held) == 13


def test_each_discarded_frame_is_released(flir):
	# A frame never released is a buffer the camera can no longer fill
	camera = TriggeredCamera(leftovers=2)
	images = list(camera.held)
	flir._discardAtStart[id(camera)] = "Camera0"
	assert flir.StartGrabbing(camera) is True
	assert all(image.released for image in images)
	assert flir.DiscardLeftovers(camera) == 0 # once per start
