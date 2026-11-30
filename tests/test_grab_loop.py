"""
The grab loop: preview rate, fps count, a camera that can't start grabbing,
and Basler's grab wait. No camera needed: python -m pytest tests
"""
import os, sys, types
from collections import deque

import numpy as np

from campy.cameras import unicam


def CamParams(tmp_path, **kw):
	cam_params = dict(cameraName="Camera0", cameraMake="fake", cameraSerialNo="0",
		videoFolder=str(tmp_path), frameRate=10, recTimeInSec=1, chunkLengthInSec=0.5,
		displayFrameRate=10, cameraDebug=False)
	cam_params.update(kw)
	os.makedirs(os.path.join(str(tmp_path), cam_params["cameraName"]), exist_ok=True)
	return cam_params


class FakeCamera:
	"""A camera module: frame n at n x 0.1 s. It stops the loop itself after
	`limit` tries, so that a loop that would run forever ends."""

	def __init__(self, stopReadQueue, grabbing=True, limit=50):
		self.stopReadQueue, self.grabbing, self.limit = stopReadQueue, grabbing, limit
		self.tries, self.grabbed, self.released, self.shown = 0, 0, [], []

	def module(self):
		m = types.SimpleNamespace()
		m.OpenCamera = lambda cam_params: ("camera", dict(cam_params, cameraModel="fake"))
		m.StartGrabbing = lambda camera: self.grabbing
		m.GrabFrame = self.GrabFrame
		m.GetImageArray = lambda result: np.zeros((4, 4, 3), np.uint8)
		m.GetTimeStamp = lambda result: result * 0.1
		m.DisplayImage = lambda cam_params, dispQueue, result: self.shown.append(result)
		m.ReleaseFrame = lambda result: self.released.append(result)
		m.CloseCamera = lambda cam_params, camera: None
		return m

	def GrabFrame(self, camera, frameNumber):
		self.tries += 1
		if self.tries > self.limit:
			self.stopReadQueue.append("STOP")
			raise RuntimeError("no more frames")
		if not self.grabbing:
			raise RuntimeError("not grabbing") # as a camera whose acquisition never started
		self.grabbed += 1
		return self.grabbed


def Record(monkeypatch, tmp_path, grabbing=True, **kw):
	stopReadQueue, stopWriteQueue, writeQueue = deque([], 1), deque([], 1), deque()
	fake = FakeCamera(stopReadQueue, grabbing)
	monkeypatch.setattr(unicam, "ImportCam", lambda make: fake.module())
	unicam.GrabFrames(CamParams(tmp_path, **kw), writeQueue, deque(), stopReadQueue, stopWriteQueue)
	return fake, writeQueue, stopWriteQueue


def test_a_preview_faster_than_the_camera_shows_every_frame(tmp_path):
	# Before: every frameRate-th frame, one a second
	assert unicam.GrabData(CamParams(tmp_path, frameRate=20, displayFrameRate=30))["frameRatio"] == 1
	assert unicam.GrabData(CamParams(tmp_path, frameRate=20, displayFrameRate=10))["frameRatio"] == 2


def test_a_preview_faster_than_the_camera_is_sent_every_frame(monkeypatch, tmp_path):
	fake, _, _ = Record(monkeypatch, tmp_path, displayFrameRate=30)
	assert fake.shown == list(range(1, 11))


def test_a_chunk_shorter_than_a_frame_still_records_and_releases(monkeypatch, tmp_path, capsys):
	# chunkLengthInSec 0.01 at 10 fps rounded to a chunk of 0 frames. Before,
	# CountFPS divided by it at every frame, so each frame was queued but never
	# released, and the loop never reached its frame count: it went on until
	# the camera stopped (here after 50 frames)
	fake, writeQueue, stopWriteQueue = Record(monkeypatch, tmp_path, chunkLengthInSec=0.01)
	assert len(writeQueue) == 10 and fake.released == list(range(1, 11))
	assert list(stopWriteQueue) == ["STOP"]
	out = capsys.readouterr().out
	assert "collected 1 frames" not in out # the first frame has no rate yet
	assert "collected 10 frames at 10.0 fps" in out


def test_a_camera_that_cannot_start_grabbing_stops_at_once(monkeypatch, tmp_path, capsys):
	# Before: the failed start was never checked, and the loop asked the camera
	# for frames until stopped by hand (here it stops itself after 50 tries)
	fake, writeQueue, stopWriteQueue = Record(monkeypatch, tmp_path, grabbing=False)
	assert fake.grabbed == 0 and not writeQueue
	assert list(stopWriteQueue) == ["STOP"] # the video is closed
	assert "Camera0 could not start grabbing" in capsys.readouterr().out


def test_basler_waits_for_its_next_frame(monkeypatch):
	# A grab that waits returns as soon as the frame comes; a timeout of 0 had
	# the loop poll about 1,000 times a second, an exception each time
	pylon = types.SimpleNamespace(TimeoutHandling_ThrowException="throw")
	pypylon = types.ModuleType("pypylon")
	pypylon.pylon, pypylon.genicam = pylon, types.SimpleNamespace()
	monkeypatch.setitem(sys.modules, "pypylon", pypylon)
	monkeypatch.setitem(sys.modules, "pypylon.pylon", pylon)
	monkeypatch.setitem(sys.modules, "pypylon.genicam", pypylon.genicam)
	monkeypatch.delitem(sys.modules, "campy.cameras.basler", raising=False)
	from campy.cameras import basler

	class Camera:
		def RetrieveResult(self, timeout, handling):
			self.args = (timeout, handling)
			return "result"
	camera = Camera()
	assert basler.GrabFrame(camera, 0) == "result"
	assert camera.args == (50, "throw")
