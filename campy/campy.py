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
from campy.utils.utils import HandleKeyboardInterrupt

def OpenSystems():
	# Configure parameters
	params = configurator.ConfigureParams()

	# Load Camera Systems and Devices
	systems = unicam.LoadSystems(params)
	systems = unicam.GetDeviceList(systems, params)

	# The trigger starts in Main, in this process only, once every camera is
	# grabbing (each camera process imports this module, so runs this too)
	return systems, params


def CloseSystems(systems, params):
	trigger.StopTriggers(systems, params)
	unicam.CloseSystems(systems, params)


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
	threading.Thread(
		target = unicam.GrabFrames,
		daemon = True,
		args = (cam_params, writeQueue, dispQueue, stopReadQueue, stopWriteQueue,),
		).start()

	# Start video file writer (main "consumer" process)
	writer.WriteFrames(cam_params, writeQueue, stopReadQueue, stopWriteQueue)


def InitCameraProcess(readyQueue):
	# Each camera process reports here when its camera is grabbing
	unicam.readyQueue = readyQueue


def Main():
	keyboard = HandleKeyboardInterrupt()
	interrupted = lambda: bool(keyboard.signal_received)
	with keyboard:
		# Check that the trigger Arduino answers before any camera starts: with
		# a dead one, triggered cameras would wait for frames forever
		try:
			trigger.OpenTriggers(systems, params, interrupted)
		except trigger.TriggerError as e:
			print(e, flush=True)
			CloseSystems(systems, params)
			sys.exit(1)

		# Acquire cameras in parallel with Windows- and Linux-compatible pool
		ctx = mp.get_context("spawn")
		readyQueue = ctx.Queue()
		p = ctx.Pool(params["numCams"], initializer=InitCameraProcess, initargs=(readyQueue,))
		result = p.map_async(AcquireOneCamera,range(params["numCams"]))

		# Start the trigger once every camera is grabbing, so that each camera's
		# first frame is the same pulse; not if the cameras stopped (Ctrl-C)
		if trigger.DrivesTrigger(params):
			ready, missing = unicam.WaitForCameras(readyQueue, params, result, interrupted)
			if ready and trigger.WaitToStart(systems, params, interrupted) and not result.ready():
				trigger.StartTriggers(systems, params)
		result.get()

	CloseSystems(systems, params)

# Open systems, creates global 'systems' and 'params' variables
systems, params = OpenSystems()
