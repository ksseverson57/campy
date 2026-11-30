"""
campy-acquire end to end, with emulated cameras and a fake trigger Arduino on a
pseudo-terminal (tests/fake_arduino.py): the trigger is checked before any
camera starts, and started once, from the main process, after every camera is
grabbing.
"""

import inspect, os, re, signal, subprocess, sys, time

import numpy as np
import pytest

from campy.cameras import emu

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

pytestmark = [
	pytest.mark.skipif(sys.platform == "win32", reason="the fake Arduino needs a pseudo-terminal"),
	pytest.mark.skipif(len(inspect.signature(emu.LoadDevice).parameters) != 3,
		reason="needs the emulated camera fix (emu.LoadDevice(systems, params, cam_params))"),
]


@pytest.fixture
def board():
	from fake_arduino import FakeArduino
	boards = []
	def make(**kw):
		boards.append(FakeArduino(**kw))
		return boards[-1]
	yield make
	for b in boards:
		b.close()


def write_clip(path, frames=20):
	import imageio_ffmpeg
	w = imageio_ffmpeg.write_frames(path, (64, 48), fps=20, pix_fmt_in="rgb24", macro_block_size=16)
	w.send(None)
	for i in range(frames):
		w.send(np.full((48, 64, 3), 8 * i, np.uint8))
	w.close()


def setup(tmp_path, port, recTimeInSec=10):
	for name in ("Camera0", "Camera1"):
		(tmp_path / name).mkdir()
		write_clip(str(tmp_path / name / "clip.mp4")) # emu plays videoFilename minus its first 3 characters
	config = tmp_path / "config.yaml"
	config.write_text("\n".join([
		"numCams: 2", 'cameraMake: "emu"', 'videoFolder: "{}"'.format(tmp_path), 'videoFilename: "emuclip.mp4"',
		"frameRate: 20", "recTimeInSec: {}".format(recTimeInSec), "chunkLengthInSec: 1", "displayFrameRate: 0",
		"frameWidth: 64", "frameHeight: 48", 'pixelFormatInput: "rgb24"', 'pixelFormatOutput: "yuv420p"',
		"gpuID: -1", 'codec: "h264"', "startArduino: True", 'triggerController: "arduino"',
		'serialPort: "{}"'.format(port), "digitalPins: [2, 3]", ""]))
	env = dict(os.environ, PYTHONPATH=REPO, PYTHONUNBUFFERED="1", QT_QPA_PLATFORM="offscreen")
	code = "import sys; sys.argv = ['campy-acquire', sys.argv[1]]; from campy.campy import Main; Main()"
	return [sys.executable, "-c", code, str(config)], env


def videos(tmp_path):
	return [p for p in tmp_path.glob("Camera*/emuclip.mp4") if p.stat().st_size > 0]


def test_trigger_starts_once_after_every_camera_is_grabbing(tmp_path, board):
	b = board()
	# Emulated cameras record from when they open, not from the first trigger, so
	# a long recording: the stop must come > 5 s after the start, or the sketch
	# throws it away (it does so with real cameras too, after a Ctrl-C that soon)
	cmd, env = setup(tmp_path, b.port, recTimeInSec=15)
	proc = subprocess.run(cmd, cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=120)
	out = proc.stdout
	assert proc.returncode == 0, out + proc.stderr

	lines = out.splitlines()
	def first(pattern):
		return next(i for i, line in enumerate(lines) if re.search(pattern, line))
	answered = first(r"Arduino on port .* answered\.")
	triggering = first(r"Arduino on port .* is triggering pins \[2, 3\] at 20 fps\.")
	assert answered < first(r"Camera0 ready to trigger") < triggering
	assert answered < first(r"Camera1 ready to trigger") < triggering
	assert first(r"All 2 cameras are ready\.") < triggering

	# The sketch takes the stop a second after campy sent it (it waits for one more digit)
	deadline = time.monotonic() + 3
	while len(b.commands) < 3 and time.monotonic() < deadline:
		time.sleep(0.1)
	# The sketch took three commands: the check (0 fps), one start, and the stop at
	# the end. Each camera process used to send its own start too, before any camera was open.
	assert [(c[1], c[2]) for c in b.commands] == [([2, 3], 0.0), ([2, 3], 20.0), ([2, 3], 0.0)], b.said()
	assert b.said().count("2,2,3,20") == 1, b.said()
	assert [rate for _, rate in b.pulsing] == [20.0, 0.0]
	assert len(videos(tmp_path)) == 2


def test_a_dead_trigger_arduino_stops_campy_before_any_camera_starts(tmp_path, board):
	b = board(answer=False)
	cmd, env = setup(tmp_path, b.port)
	t0 = time.monotonic()
	proc = subprocess.run(cmd, cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=120)
	out = proc.stdout
	assert proc.returncode == 1, out + proc.stderr
	assert "The trigger Arduino on {} did not answer".format(b.port) in out
	assert "ready to trigger" not in out and videos(tmp_path) == []
	assert time.monotonic() - t0 < 60


def test_a_missing_serial_port_stops_campy_before_any_camera_starts(tmp_path):
	cmd, env = setup(tmp_path, "/dev/no-such-port")
	proc = subprocess.run(cmd, cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=120)
	out = proc.stdout
	assert proc.returncode == 1, out + proc.stderr
	assert "Could not open the trigger Arduino's serial port /dev/no-such-port" in out
	assert "ready to trigger" not in out and videos(tmp_path) == []


def test_ctrl_c_during_the_check_stops_campy_at_once(tmp_path, board):
	b = board(answer=False)
	cmd, env = setup(tmp_path, b.port)
	proc = subprocess.Popen(cmd, cwd=str(tmp_path), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
	out = []
	try:
		for line in proc.stdout:
			out.append(line)
			if "Checking the trigger Arduino" in line:
				break
		t0 = time.monotonic()
		proc.send_signal(signal.SIGINT)
		rest, _ = proc.communicate(timeout=30)
		out.append(rest)
	finally:
		proc.kill()
	out = "".join(out)
	assert proc.returncode == 1, out
	assert time.monotonic() - t0 < 3, out
	assert "Stopped (Ctrl-C) while checking the trigger Arduino" in out
	assert "ready to trigger" not in out and videos(tmp_path) == []
