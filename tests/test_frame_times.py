"""
Frame times and metadata are saved even when something goes wrong.

Runs unicam.GrabFrames on a stand-in camera module (no camera, no ffmpeg):
python -m pytest tests
"""
import builtins, csv, os, types
from collections import deque

import numpy as np
import pytest
from scipy import io as sio

from campy.cameras import unicam


class FakeCamera:
	"""A camera module: frames 1, 2, ... with timestamps 0.1 s apart (in ns,
	as FLIR and Basler give them). fail_stamp: frame numbers whose timestamp
	can't be read."""

	def __init__(self, fail_stamp=(), fail_display=()):
		self.fail_stamp, self.fail_display = set(fail_stamp), set(fail_display)
		self.grabbed, self.released = 0, []

	def module(self):
		m = types.SimpleNamespace()
		m.OpenCamera = lambda cam_params: ("camera", dict(cam_params, cameraModel="fake"))
		m.StartGrabbing = lambda camera: True
		m.GrabFrame = self.GrabFrame
		m.GetImageArray = lambda result: np.zeros((4, 4, 3), np.uint8)
		m.GetTimeStamp = self.GetTimeStamp
		m.DisplayImage = self.DisplayImage
		m.ReleaseFrame = lambda result: self.released.append(result)
		m.CloseCamera = lambda cam_params, camera: None
		return m

	def GrabFrame(self, camera, frameNumber):
		self.grabbed += 1
		return self.grabbed

	def GetTimeStamp(self, result):
		if result in self.fail_stamp:
			raise RuntimeError("no chunk data")
		return 1000 + result * 0.1

	def DisplayImage(self, cam_params, dispQueue, result):
		if result in self.fail_display:
			raise RuntimeError("display failed")


def CamParams(folder, **kw):
	cam_params = dict(cameraName="Camera0", cameraMake="fake", cameraSerialNo="0",
		videoFolder=str(folder), frameRate=10, recTimeInSec=1, chunkLengthInSec=0.5,
		displayFrameRate=10, cameraDebug=False)
	cam_params.update(kw)
	os.makedirs(os.path.join(str(folder), cam_params["cameraName"]), exist_ok=True)
	return cam_params


def Record(monkeypatch, folder, fake, **kw):
	monkeypatch.setattr(unicam, "ImportCam", lambda make: fake.module())
	cam_params = CamParams(folder, **kw)
	writeQueue = deque()
	unicam.GrabFrames(cam_params, writeQueue, deque(), deque(), deque())
	return os.path.join(str(folder), cam_params["cameraName"]), writeQueue


def ReadCsv(path, encoding="utf-8"):
	with open(path, newline="", encoding=encoding) as f:
		return {row[0]: row[1] for row in csv.reader(f)}


def test_a_normal_recording_saves_every_file(monkeypatch, tmp_path):
	fake = FakeCamera()
	folder, queue = Record(monkeypatch, tmp_path, fake)
	x = np.load(os.path.join(folder, "frametimes.npy"))
	assert x.shape == (2, 10) and len(queue) == 10
	assert list(x[0]) == list(range(1, 11))
	assert np.allclose(x[1], np.arange(10) * 0.1)
	mat = sio.loadmat(os.path.join(folder, "frametimes.mat"))
	assert np.array_equal(mat["frameNumber"][0], x[0]) and np.array_equal(mat["timeStamp"][0], x[1])
	meta = ReadCsv(os.path.join(folder, "metadata.csv"))
	assert meta["totalFrames"] == "10" and float(meta["totalTime"]) == pytest.approx(0.9)
	assert fake.released == list(range(1, 11))


def test_a_frame_without_a_timestamp_is_released_and_recorded_with_nan(monkeypatch, tmp_path):
	# Before: the frame was queued and numbered, then GetTimeStamp raised, so
	# ReleaseFrame was skipped (a camera stalls once its buffers are used up)
	# and timeStamp was one shorter than frameNumber: no file was saved
	fake = FakeCamera(fail_stamp={3})
	folder, queue = Record(monkeypatch, tmp_path, fake)
	assert sorted(fake.released) == list(range(1, fake.grabbed + 1))
	x = np.load(os.path.join(folder, "frametimes.npy"))
	assert x.shape == (2, 10) and len(queue) == 10 # one video frame per row
	assert list(x[0]) == list(range(1, 11))
	assert np.isnan(x[1][2]) and np.isfinite(np.delete(x[1], 2)).all()
	meta = ReadCsv(os.path.join(folder, "metadata.csv"))
	assert meta["framesWithoutTimeStamp"] == "1"
	assert os.path.exists(os.path.join(folder, "frametimes.mat"))


def test_the_first_frame_without_a_timestamp_still_zeroes_the_rest(monkeypatch, tmp_path):
	fake = FakeCamera(fail_stamp={1})
	folder, _ = Record(monkeypatch, tmp_path, fake)
	x = np.load(os.path.join(folder, "frametimes.npy"))
	assert np.isnan(x[1][0]) and x[1][1] == 0 and np.allclose(x[1][1:], np.arange(9) * 0.1)


def test_a_frame_whose_display_fails_is_released(monkeypatch, tmp_path):
	fake = FakeCamera(fail_display={4})
	Record(monkeypatch, tmp_path, fake)
	assert sorted(fake.released) == list(range(1, fake.grabbed + 1))


def test_a_one_frame_recording_is_saved(monkeypatch, tmp_path):
	# Before: 1 frame over 0 s divided by zero, and nothing was saved
	folder, _ = Record(monkeypatch, tmp_path, FakeCamera(), recTimeInSec=0.1)
	assert np.load(os.path.join(folder, "frametimes.npy")).shape == (2, 1)
	assert ReadCsv(os.path.join(folder, "metadata.csv"))["totalFrames"] == "1"


def test_metadata_csv_is_utf8_whatever_the_locale(monkeypatch, tmp_path):
	# Windows opens a text file in its locale's encoding (cp1252) unless told
	# otherwise: a camera name outside it couldn't be written at all
	def LocaleOpen(file, mode="r", *args, encoding=None, **kwargs):
		if "b" not in mode and encoding is None:
			encoding = "cp1252"
		return builtins.open(file, mode, *args, encoding=encoding, **kwargs)
	monkeypatch.setattr(unicam, "open", LocaleOpen, raising=False)
	folder, _ = Record(monkeypatch, tmp_path, FakeCamera(), cameraName="Kamera_東")
	assert ReadCsv(os.path.join(folder, "metadata.csv"))["cameraName"] == "Kamera_東"


def test_a_mat_that_cannot_be_written_keeps_metadata_csv_and_leaves_no_part(monkeypatch, tmp_path):
	def BrokenSavemat(file, *args, **kwargs):
		f = open(file, "wb") if isinstance(file, str) else file
		f.write(b"part of a .mat")
		f.flush()
		raise OSError("disk full")
	monkeypatch.setattr(unicam.sio, "savemat", BrokenSavemat)
	folder, _ = Record(monkeypatch, tmp_path, FakeCamera())
	assert ReadCsv(os.path.join(folder, "metadata.csv"))["totalFrames"] == "10"
	assert not os.path.exists(os.path.join(folder, "frametimes.mat"))
	assert not os.path.exists(os.path.join(folder, "frametimes.mat.tmp"))
