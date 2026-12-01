"""
campy stops a recording cleanly, as at Ctrl-C, before the disk is full
(stopAtFreeGB). No camera or ffmpeg needed: python -m pytest tests
"""
import collections, sys, threading, time
from argparse import ArgumentParser
from collections import deque

import pytest

from campy import configurator, writer

GB = 1e9


def Usage(free):
	return lambda path: collections.namedtuple("usage", "total used free")(100 * GB, 100 * GB - free, free)


def CamParams(tmp_path, **kw):
	cam_params = dict(cameraName="Camera0", videoFolder=str(tmp_path), stopAtFreeGB=2)
	cam_params.update(kw)
	(tmp_path / cam_params["cameraName"]).mkdir(exist_ok=True)
	return cam_params


def test_below_stop_at_free_gb_the_disk_is_nearly_full(monkeypatch, tmp_path, capsys):
	monkeypatch.setattr(writer.shutil, "disk_usage", Usage(1.999 * GB))
	assert writer.DiskNearlyFull(CamParams(tmp_path), str(tmp_path))
	out = capsys.readouterr().out
	assert "only 1.99 GB free" in out and "stopAtFreeGB: 2" in out
	monkeypatch.setattr(writer.shutil, "disk_usage", Usage(2.5 * GB))
	assert not writer.DiskNearlyFull(CamParams(tmp_path), str(tmp_path))


def test_stop_at_free_gb_0_never_stops(monkeypatch, tmp_path):
	def Unused(path):
		raise AssertionError("disk_usage read with stopAtFreeGB 0")
	monkeypatch.setattr(writer.shutil, "disk_usage", Unused)
	assert not writer.DiskNearlyFull(CamParams(tmp_path, stopAtFreeGB=0), str(tmp_path))


def test_a_disk_that_cannot_be_read_does_not_stop_the_recording(monkeypatch, tmp_path):
	def Broken(path):
		raise OSError("gone")
	monkeypatch.setattr(writer.shutil, "disk_usage", Broken)
	assert not writer.DiskNearlyFull(CamParams(tmp_path), str(tmp_path))


class FakeWriter:
	def __init__(self):
		self.frames, self.closed = [], False

	def send(self, frame):
		self.frames.append(frame)

	def close(self):
		self.closed = True


def RunWriteFrames(monkeypatch, tmp_path, free, **kw):
	# WriteFrames in this (the main) thread, as campy runs it, with a grabber
	# thread that queues a frame every 10 ms until it is told to stop (or 3 s).
	# The disk has 50 GB free for its first 0.5 s, then `free`.
	fake = FakeWriter()
	monkeypatch.setattr(writer, "OpenWriter",
		lambda cam_params, queue: (fake, True, {"queue": queue, "message": "STOP"}))
	start = time.monotonic()
	monkeypatch.setattr(writer.shutil, "disk_usage",
		lambda path: Usage(50 * GB if time.monotonic() - start < 0.5 else free)(path))
	monkeypatch.setattr(writer, "DISK_CHECK_SEC", 0.1, raising=False)
	writeQueue, stopReadQueue, stopWriteQueue = deque(), deque([], 1), deque([], 1)
	queued = []

	def Grab():
		start = time.monotonic()
		while not stopReadQueue and time.monotonic() - start < 3:
			queued.append(len(queued))
			writeQueue.append(queued[-1])
			time.sleep(0.01)
		stopWriteQueue.append("STOP") # as GrabFrames does once the camera is closed

	grabber = threading.Thread(target=Grab, daemon=True)
	grabber.start()
	writer.WriteFrames(CamParams(tmp_path, **kw), writeQueue, stopReadQueue, stopWriteQueue)
	grabber.join(5)
	return fake, queued, stopReadQueue


def test_a_nearly_full_disk_stops_the_recording_as_ctrl_c_does(monkeypatch, tmp_path):
	fake, queued, stopReadQueue = RunWriteFrames(monkeypatch, tmp_path, free=1 * GB)
	assert list(stopReadQueue) == ["STOP"] # the grabber stops, closes the camera and saves metadata
	assert 20 < len(queued) < 150 # stopped within about 0.1 s of the disk filling, not at 3 s
	assert fake.frames == queued and fake.closed # every grabbed frame written, and the video closed


def test_enough_free_space_records_on(monkeypatch, tmp_path):
	fake, queued, stopReadQueue = RunWriteFrames(monkeypatch, tmp_path, free=50 * GB)
	assert not stopReadQueue and fake.frames == queued and fake.closed


def ParsedParams(monkeypatch, tmp_path, *args):
	config = tmp_path / "config.yaml"
	config.write_text("numCams: 1\ncameraMake: emu\n")
	monkeypatch.setattr(sys, "argv", ["campy-acquire", str(config)] + list(args))
	return configurator.CombineConfigAndClargs(configurator.ParseClargs(ArgumentParser()))


def test_stop_at_free_gb_defaults_to_2_and_can_be_turned_off(monkeypatch, tmp_path):
	assert ParsedParams(monkeypatch, tmp_path)["stopAtFreeGB"] == 2
	assert ParsedParams(monkeypatch, tmp_path, "--stopAtFreeGB", "0")["stopAtFreeGB"] == 0
	assert ParsedParams(monkeypatch, tmp_path, "--stopAtFreeGB", "10.5")["stopAtFreeGB"] == pytest.approx(10.5)
