"""
frametimes.npy is written while the recording runs (campy/frametimes.py).
"""
import os, subprocess, sys, textwrap

import numpy as np
from scipy import io as sio

from campy import frametimes

HERE = os.path.dirname(os.path.abspath(__file__))


def test_a_killed_recording_keeps_its_frame_times_up_to_the_last_batch(tmp_path):
	# The camera process dies at its 26th frame (10 fps: a batch every 10
	# frames). Before, frame times were kept in memory until the camera closed:
	# none were saved
	child = textwrap.dedent("""
		import os, sys
		from collections import deque
		sys.path.insert(0, {here!r})
		from test_frame_times import FakeCamera, CamParams
		from campy.cameras import unicam

		class Dying(FakeCamera):
			def GrabFrame(self, camera, frameNumber):
				if self.grabbed == 25:
					sys.stdout.flush()
					os._exit(9) # as a kill: nothing more runs
				return FakeCamera.GrabFrame(self, camera, frameNumber)

		unicam.ImportCam = lambda make: Dying().module()
		unicam.GrabFrames(CamParams({folder!r}, recTimeInSec=10), deque(), deque(), deque(), deque())
		""").format(here=HERE, folder=str(tmp_path))
	env = dict(os.environ, PYTHONPATH=os.pathsep.join([os.path.dirname(HERE), os.environ.get("PYTHONPATH", "")]))
	done = subprocess.run([sys.executable, "-c", child], env=env, capture_output=True, text=True, timeout=60)
	assert done.returncode == 9, done.stdout + done.stderr
	x = np.load(os.path.join(str(tmp_path), "Camera0", "frametimes.npy"))
	assert x.shape == (2, 20)
	assert list(x[0]) == list(range(1, 21)) and np.allclose(x[1], np.arange(20) * 0.1)


def test_frametimes_npy_holds_the_array_np_save_wrote(tmp_path):
	path = str(tmp_path / "Camera0" / "frametimes.npy")
	times = frametimes.FrameTimes(path, every=4)
	stamps = 1000 + np.arange(1, 11) * 0.1
	for n, t in enumerate(stamps, 1):
		times.Add(n, t)
	times.Close()
	before = np.array([list(range(1, 11)), [t - stamps[0] for t in stamps]]) # as SaveMetadata built it
	x = np.load(path)
	assert x.shape == before.shape and x.dtype == before.dtype
	assert np.array_equal(x, before) # bit for bit
	assert times.count == 10 and times.lastFrameNumber == 10 and times.last == before[1][-1]


def test_a_file_cut_off_before_its_header_says_only_what_it_holds(tmp_path):
	path = str(tmp_path / "frametimes.npy")
	times = frametimes.FrameTimes(path, every=5)
	for n in range(1, 11):
		times.Add(n, n * 0.5)
	# The next batch's frames, as written just before a kill, with the header
	# not yet rewritten
	with open(path, "ab") as f:
		f.write(np.array([[11, 5.0], [12, 5.5]], "<f8").tobytes() + b"\x00\x01")
	x = np.load(path)
	assert x.shape == (2, 10) and list(x[0]) == list(range(1, 11))


def test_a_write_that_fails_is_tried_again(tmp_path, capsys):
	blocker = tmp_path / "Camera0" # a file where the folder should be
	blocker.write_text("")
	times = frametimes.FrameTimes(str(blocker / "frametimes.npy"), every=3)
	for n in range(1, 5):
		times.Add(n, float(n))
	assert "Could not write" in capsys.readouterr().out
	blocker.unlink()
	for n in range(5, 8):
		times.Add(n, float(n))
	times.Close()
	x = np.load(str(blocker / "frametimes.npy"))
	assert list(x[0]) == list(range(1, 8)) and list(x[1]) == list(range(7))


def test_a_normal_recording_writes_the_same_files(monkeypatch, tmp_path):
	sys.path.insert(0, HERE)
	try:
		from test_frame_times import FakeCamera, Record
	finally:
		sys.path.remove(HERE)
	folder, _ = Record(monkeypatch, tmp_path, FakeCamera(fail_stamp={4}))
	x = np.load(os.path.join(folder, "frametimes.npy"))
	assert x.shape == (2, 10) and np.isnan(x[1][3])
	mat = sio.loadmat(os.path.join(folder, "frametimes.mat"))
	assert mat["frameNumber"].dtype.kind == "i" and list(mat["frameNumber"][0]) == list(range(1, 11))
	assert np.array_equal(mat["timeStamp"][0], x[1], equal_nan=True)
	assert sorted(os.listdir(folder)) == ["frametimes.mat", "frametimes.npy", "metadata.csv"]
