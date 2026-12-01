"""
One failing camera doesn't take the others down, campy says which one failed
and why, and the trigger and camera systems always close.
"""

import importlib, signal, sys, threading, time
import multiprocessing as mp

import pytest

from campy.utils import utils
from campy.utils.utils import HandleKeyboardInterrupt, WaitForCameras
import camera_targets as targets

ctx = mp.get_context("spawn")
NAMES = ["Camera0", "Camera1", "Camera2"]


class Interrupts:
	# Stands in for HandleKeyboardInterrupt
	count = 0


def Start(*targetsAndArgs):
	processes = [ctx.Process(target=t, args=a, daemon=True) for t, a in targetsAndArgs]
	for p in processes:
		p.start()
	return processes


def Wait(processes, errors, interrupts=None, timeout=30, **kwargs):
	# WaitForCameras, failing the test instead of hanging it
	result = {}
	t = threading.Thread(target=lambda: result.update(failures=WaitForCameras(
		processes, NAMES[:len(processes)], errors, interrupts, every=0.1, **kwargs)), daemon=True)
	t.start()
	t.join(timeout)
	for p in processes:
		if p.is_alive():
			p.kill()
	assert not t.is_alive(), "WaitForCameras did not return"
	return result["failures"]


# WaitForCameras

def test_failed_camera_is_named_with_why_and_the_others_finish(tmp_path):
	errors = ctx.SimpleQueue()
	processes = Start(
		(targets.Record, (str(tmp_path / "0"), 1.5)),
		(targets.Fail, (errors, 1, "FileNotFoundError: no such file")),
		(targets.Record, (str(tmp_path / "2"), 1.5)),
		)
	failures = Wait(processes, errors)
	assert failures == {"Camera1": "FileNotFoundError: no such file"}
	assert (tmp_path / "0").read_text() == "saved"
	assert (tmp_path / "2").read_text() == "saved"


def test_camera_failure_is_said_at_once(tmp_path, capsys):
	errors = ctx.SimpleQueue()
	processes = Start(
		(targets.Fail, (errors, 0, "RuntimeError: broke")),
		(targets.Hang, ()),
		)
	start = time.monotonic()
	t = threading.Thread(target=WaitForCameras, args=(processes, NAMES[:2], errors, None, 0.1), daemon=True)
	t.start()
	try:
		while "Camera0 did not record to the end: RuntimeError: broke" not in capsys.readouterr().out:
			assert time.monotonic() - start < 20, "the failure was not said while the other camera ran"
			time.sleep(0.1)
		assert processes[1].is_alive()
	finally:
		for p in processes:
			p.kill()
		t.join(10)


def test_camera_process_that_dies_does_not_hang_campy(tmp_path):
	errors = ctx.SimpleQueue()
	processes = Start(
		(targets.Record, (str(tmp_path / "0"), 1.5)),
		(targets.Die, (3,)),
		)
	failures = Wait(processes, errors)
	assert failures == {"Camera1": "its process ended unexpectedly (exit code 3)"}
	assert (tmp_path / "0").read_text() == "saved"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
def test_killed_camera_process_is_named_with_its_signal(tmp_path):
	errors = ctx.SimpleQueue()
	processes = Start((targets.DieBySignal, ()),)
	failures = Wait(processes, errors)
	assert failures == {"Camera0": "its process ended unexpectedly (exit code -9)"}


def test_second_ctrl_c_stops_a_camera_that_hangs(tmp_path):
	errors = ctx.SimpleQueue()
	interrupts = Interrupts()
	processes = Start(
		(targets.Record, (str(tmp_path / "0"), 0.5)),
		(targets.Hang, ()),
		)
	aliveAfterFirst = []
	def Press():
		time.sleep(2)
		interrupts.count = 1
		time.sleep(1)
		aliveAfterFirst.append(processes[1].is_alive())
		interrupts.count = 2
	threading.Thread(target=Press, daemon=True).start()
	failures = Wait(processes, errors, interrupts)
	assert aliveAfterFirst == [True], "the first Ctrl-C stopped the camera"
	assert failures == {"Camera1": "stopped by a second Ctrl-C before it closed"}
	assert (tmp_path / "0").read_text() == "saved"


@pytest.mark.skipif(sys.platform == "win32", reason="terminate cannot be ignored on Windows")
def test_camera_that_ignores_terminate_is_killed():
	errors = ctx.SimpleQueue()
	interrupts = Interrupts()
	processes = Start((targets.HangIgnoringTerminate, ()),)
	time.sleep(1) # let it ignore SIGTERM
	interrupts.count = 2
	start = time.monotonic()
	failures = Wait(processes, errors, interrupts, grace=1)
	assert failures == {"Camera0": "stopped by a second Ctrl-C before it closed"}
	assert time.monotonic() - start < 10
	assert processes[0].exitcode == -signal.SIGKILL


def test_ctrl_c_that_interrupts_the_wait_keeps_waiting(tmp_path, monkeypatch):
	# On Windows a Ctrl-C makes multiprocessing's wait raise InterruptedError
	realWait = utils.wait
	calls = {"n": 0}
	def InterruptedWait(*args, **kwargs):
		calls["n"] += 1
		if calls["n"] <= 3:
			raise InterruptedError
		return realWait(*args, **kwargs)
	monkeypatch.setattr(utils, "wait", InterruptedWait)

	errors = ctx.SimpleQueue()
	processes = Start((targets.Record, (str(tmp_path / "0"), 1)),)
	failures = Wait(processes, errors, Interrupts())
	assert failures == {}
	assert calls["n"] > 3
	assert (tmp_path / "0").read_text() == "saved"


# HandleKeyboardInterrupt

def test_ctrl_c_is_counted_and_does_not_raise():
	old = signal.getsignal(signal.SIGINT)
	try:
		with HandleKeyboardInterrupt() as interrupts:
			signal.raise_signal(signal.SIGINT)
			assert interrupts.count == 1
	finally:
		signal.signal(signal.SIGINT, old)


def test_two_presses_within_a_second_count_as_one(monkeypatch):
	now = {"t": 100.0}
	monkeypatch.setattr(utils.time, "monotonic", lambda: now["t"])
	interrupts = HandleKeyboardInterrupt()
	interrupts.handler(signal.SIGINT, None)
	now["t"] += 0.5
	interrupts.handler(signal.SIGINT, None)
	assert interrupts.count == 1
	now["t"] += 1.5
	interrupts.handler(signal.SIGINT, None)
	assert interrupts.count == 2


# campy.campy: one camera's process, and Main

CONFIG = """\
videoFolder: "{folder}"
numCams: 2
cameraMake: "emu"
cameraNames: ["Camera0", "Camera1"]
frameRate: 30
recTimeInSec: 1
"""


@pytest.fixture
def campy_main(tmp_path, monkeypatch):
	# campy.campy opens the camera systems as it is imported, from the config on
	# the command line: an emulated one here
	config = tmp_path / "config.yaml"
	config.write_text(CONFIG.format(folder=tmp_path.as_posix()))
	monkeypatch.setattr(sys, "argv", ["campy-acquire", str(config)])
	sys.modules.pop("campy.campy", None)
	module = importlib.import_module("campy.campy")
	yield module
	sys.modules.pop("campy.campy", None)


def FakeCamera(campy_main, monkeypatch, grab, write):
	# AcquireOneCamera with stand-ins for the camera thread and the writer
	monkeypatch.setattr(campy_main.configurator, "ConfigureCamParams",
		lambda systems, params, n_cam: {"cameraName": "Camera%d" % n_cam})
	monkeypatch.setattr(campy_main.display, "DisplayFrames", lambda cam_params, dispQueue: None)
	monkeypatch.setattr(campy_main.unicam, "GrabFrames", grab)
	monkeypatch.setattr(campy_main.writer, "WriteFrames", write)


def test_failed_writer_still_closes_the_camera_and_saves_metadata(campy_main, monkeypatch):
	closed = threading.Event()
	def Grab(cam_params, writeQueue, dispQueue, stopReadQueue, stopWriteQueue):
		while not stopReadQueue:
			time.sleep(0.01)
		time.sleep(0.2) # closing the camera and saving metadata
		closed.set()
		stopWriteQueue.append("STOP")
	def Write(cam_params, writeQueue, stopReadQueue, stopWriteQueue):
		time.sleep(0.2)
		raise BrokenPipeError("ffmpeg stopped")
	FakeCamera(campy_main, monkeypatch, Grab, Write)

	with pytest.raises(BrokenPipeError):
		campy_main.AcquireOneCamera(1)
	assert closed.is_set(), "the camera was not closed, nor its metadata saved"


def test_failed_camera_thread_stops_the_writer_and_fails_the_camera(campy_main, monkeypatch):
	writerClosed = threading.Event()
	def Grab(cam_params, writeQueue, dispQueue, stopReadQueue, stopWriteQueue):
		raise UnboundLocalError("cannot access local variable 'camera'")
	def Write(cam_params, writeQueue, stopReadQueue, stopWriteQueue):
		start = time.monotonic()
		while not stopWriteQueue:
			if time.monotonic() - start > 5:
				raise TimeoutError("the writer was never told to stop")
			time.sleep(0.01)
		writerClosed.set()
	FakeCamera(campy_main, monkeypatch, Grab, Write)

	with pytest.raises(UnboundLocalError):
		campy_main.AcquireOneCamera(0)
	assert writerClosed.is_set()


def test_trigger_that_fails_to_stop_does_not_keep_camera_systems_open(campy_main, monkeypatch):
	closed = []
	def StopTriggers(systems, params):
		raise KeyError("serialCommand")
	monkeypatch.setattr(campy_main.trigger, "StopTriggers", StopTriggers)
	monkeypatch.setattr(campy_main.unicam, "CloseSystems", lambda systems, params: closed.append(True))
	campy_main.CloseSystems({}, {})
	assert closed == [True]


class FakeContext:
	# Camera processes that never start: Main's WaitForCameras is replaced
	def SimpleQueue(self):
		return None
	def Process(self, target, args, daemon):
		class P:
			def start(self):
				pass
		return P()


def test_main_exits_1_and_lists_failed_cameras_and_closes_systems(campy_main, monkeypatch, capsys):
	closed = []
	monkeypatch.setattr(campy_main.mp, "get_context", lambda method: FakeContext())
	monkeypatch.setattr(campy_main, "CloseSystems", lambda systems, params: closed.append(True))
	monkeypatch.setattr(campy_main, "WaitForCameras",
		lambda processes, names, errors, interrupts: {"Camera1": "RuntimeError: broke"})
	old = signal.getsignal(signal.SIGINT)
	try:
		with pytest.raises(SystemExit) as exit:
			campy_main.Main()
	finally:
		signal.signal(signal.SIGINT, old)
	assert exit.value.code == 1
	assert closed == [True]
	assert "1 of 2 cameras did not record to the end:\n  Camera1: RuntimeError: broke" in capsys.readouterr().out


def test_main_closes_systems_when_waiting_fails(campy_main, monkeypatch):
	closed = []
	def Broken(processes, names, errors, interrupts):
		raise RuntimeError("main broke")
	monkeypatch.setattr(campy_main.mp, "get_context", lambda method: FakeContext())
	monkeypatch.setattr(campy_main, "CloseSystems", lambda systems, params: closed.append(True))
	monkeypatch.setattr(campy_main, "WaitForCameras", Broken)
	old = signal.getsignal(signal.SIGINT)
	try:
		with pytest.raises(RuntimeError):
			campy_main.Main()
	finally:
		signal.signal(signal.SIGINT, old)
	assert closed == [True]


def test_main_exits_normally_when_every_camera_recorded(campy_main, monkeypatch):
	monkeypatch.setattr(campy_main.mp, "get_context", lambda method: FakeContext())
	monkeypatch.setattr(campy_main, "CloseSystems", lambda systems, params: None)
	monkeypatch.setattr(campy_main, "WaitForCameras", lambda processes, names, errors, interrupts: {})
	old = signal.getsignal(signal.SIGINT)
	try:
		campy_main.Main()
	finally:
		signal.signal(signal.SIGINT, old)
