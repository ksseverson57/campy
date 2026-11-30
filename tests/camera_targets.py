"""
Stand-ins for camera processes, for tests/test_camera_failure.py.
They live in their own module so that spawned processes can import them
without importing campy.campy (which opens the camera systems at import).
"""

import os, signal, sys, time


def Record(path, seconds):
	# A camera that records to the end
	time.sleep(seconds)
	with open(path, "w") as f:
		f.write("saved")


def Fail(errors, n_cam, why):
	# A camera whose process says why it failed, as campy.RunCamera does
	errors.put((n_cam, why))
	os._exit(1)


def Die(code):
	# A camera process that dies without saying anything (a crash in a driver)
	os._exit(code)


def DieBySignal():
	# A camera process that is killed
	os.kill(os.getpid(), signal.SIGKILL)
	time.sleep(60)


def Hang():
	# A camera that hangs as it closes
	time.sleep(600)


def HangIgnoringTerminate():
	# A camera that hangs, and does not end when terminated
	signal.signal(signal.SIGTERM, signal.SIG_IGN)
	time.sleep(600)
