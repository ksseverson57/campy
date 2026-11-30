"""
CamPy: Python-based multi-camera recording software.
Integrates machine vision camera APIs with ffmpeg real-time compression.
Outputs one MP4 video file and metadata files for each camera

"campy" is the main console. 
User inputs are loaded from config yaml file using a command line interface (CLI) 
configurator parses the config arguments (and default params) into "params" dictionary.
configurator assigns params to each camera stream in the "cam_params" dictionary.
	* Camera index is set by "cameraSelection".
	* If param is string, it is applied to all cameras.
	* If param is list of strings, it is assigned to each camera, ordered by camera index.
Camera streams are acquired and encoded in parallel using multiprocessing.

Usage: 
campy-acquire ./configs/campy_config.yaml
"""

import os, time, sys, logging, threading, queue
from collections import deque
import multiprocessing as mp
from campy import writer, display, configurator
from campy.trigger import trigger
from campy.cameras import unicam
from campy.utils.utils import HandleKeyboardInterrupt, WaitForCameras

def OpenSystems():
	# Configure parameters
	params = configurator.ConfigureParams()

	# Load Camera Systems and Devices
	systems = unicam.LoadSystems(params)
	systems = unicam.GetDeviceList(systems, params)

	# Start camera triggers if configured
	systems = trigger.StartTriggers(systems, params)

	return systems, params


def CloseSystems(systems, params):
	# Each step runs even if the one before it fails
	try:
		trigger.StopTriggers(systems, params)
	except Exception as e:
		logging.error("Caught exception at campy.py CloseSystems (trigger): {}".format(e))
	try:
		unicam.CloseSystems(systems, params)
	except Exception as e:
		logging.error("Caught exception at campy.py CloseSystems (cameras): {}".format(e))


def AcquireOneCamera(n_cam):
	# Initialize param dictionary for this camera stream
	cam_params = configurator.ConfigureCamParams(systems, params, n_cam)

	# Initialize queues for display, video writer, and stop messages
	dispQueue = deque([], 2)
	writeQueue = deque()
	stopReadQueue = deque([],1)
	stopWriteQueue = deque([],1)

	# Start image window display thread
	threading.Thread(
		target = display.DisplayFrames,
		daemon = True,
		args = (cam_params, dispQueue,),
		).start()

	# Start grabbing frames ("producer" thread)
	grabErrors = []
	grab = threading.Thread(
		target = GrabFrames,
		daemon = True,
		args = (cam_params, writeQueue, dispQueue, stopReadQueue, stopWriteQueue, grabErrors,),
		)
	grab.start()

	# Start video file writer (main "consumer" process)
	try:
		writer.WriteFrames(cam_params, writeQueue, stopReadQueue, stopWriteQueue)
	finally:
		# If the writer failed, stop the camera: it still closes and saves its metadata
		stopReadQueue.append("STOP")
		grab.join()

	if grabErrors:
		raise grabErrors[0]


def GrabFrames(cam_params, writeQueue, dispQueue, stopReadQueue, stopWriteQueue, grabErrors):
	# If the camera fails, the writer still closes the video, and the camera's
	# process says why
	try:
		unicam.GrabFrames(cam_params, writeQueue, dispQueue, stopReadQueue, stopWriteQueue)
	except Exception as e:
		grabErrors.append(e)
		stopWriteQueue.append("STOP")


def RunCamera(n_cam, errors):
	# One camera's process. If its camera fails, it tells Main why (errors)
	# and ends with exit code 1.
	code = 0
	try:
		AcquireOneCamera(n_cam)
	except Exception as e:
		logging.exception("Caught exception at campy.py RunCamera: {}".format(e))
		errors.put((n_cam, "{}: {}".format(type(e).__name__, e)))
		code = 1
	except KeyboardInterrupt:
		errors.put((n_cam, "stopped by Ctrl-C as it started"))
		code = 1

	# End now, as the pool workers that campy used to run cameras in did (they
	# were terminated): without the camera drivers' cleanup at exit, which
	# campy never ran
	sys.stdout.flush()
	sys.stderr.flush()
	os._exit(code)


def Main():
	with HandleKeyboardInterrupt() as interrupts:
		# Acquire cameras in parallel, one Windows- and Linux-compatible process
		# per camera. Main watches them: one that fails or dies is named at once,
		# and the others go on recording.
		ctx = mp.get_context("spawn")
		errors = ctx.SimpleQueue()
		cameras = [ctx.Process(target=RunCamera, args=(n, errors,), daemon=True)
			for n in range(params["numCams"])]
		names = [params["cameraNames"][n] for n in range(params["numCams"])]
		try:
			for p in cameras:
				p.start()
			failures = WaitForCameras(cameras, names, errors, interrupts)
		finally:
			# The trigger stops and the camera systems close whatever happened
			CloseSystems(systems, params)

	# A camera that did not record to the end makes campy's exit code 1
	if failures:
		print("{} of {} cameras did not record to the end:".format(len(failures), params["numCams"]))
		for name, why in failures.items():
			print("  {}: {}".format(name, why))
		sys.exit(1)

# Open systems, creates global 'systems' and 'params' variables
systems, params = OpenSystems()