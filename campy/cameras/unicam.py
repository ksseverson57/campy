"""
Unicam unifies camera APIs with common syntax to simplify multi-camera acquisition and 
reduce redundancy in campy code.
"""

import os, sys, time, csv, logging
import numpy as np
from collections import deque
from scipy import io as sio
from campy import frametimes


def ImportCam(make):
	if make == "basler":
		from campy.cameras import basler as cam
	elif make == "flir":
		from campy.cameras import flir as cam
	elif make == "emu":
		from campy.cameras import emu as cam
	else:
		print('Camera make is not supported by CamPy. Check config.', flush=True)
	return cam


def LoadSystems(params):
	try:
		systems = {}
		makes = GetMakeList(params)
		for m in range(len(makes)):
			systems[makes[m]] = {}
			cam = ImportCam(makes[m])
			systems[makes[m]]["system"] = cam.LoadSystem(params)
	except Exception as e:
		logging.error('Caught exception at camera/unicam.py LoadSystems. Check cameraMake: {}'.format(e))
		raise
	return systems


def LoadDevice(systems, params, cam_params):
	try:
		cam = ImportCam(cam_params["cameraMake"])
		cam_params = cam.LoadDevice(systems, params, cam_params)
	except Exception as e:
		logging.error('Caught exception at camera/unicam.py LoadSystems. Check cameraMake: {}'.format(e))
		raise
	return cam_params


def OpenCamera(cam_params, stopWriteQueue):
	# Import the cam module
	cam = ImportCam(cam_params["cameraMake"])

	try:
		camera, cam_params = cam.OpenCamera(cam_params)

		print("Opened {}: {} {} serial# {}".format( \
			cam_params["cameraName"],
			cam_params["cameraMake"], 
			cam_params["cameraModel"],
			cam_params["cameraSerialNo"]))

	except Exception as e:
		logging.error("Caught error at cameras/unicam.py OpenCamera: {}".format(e))
		stopWriteQueue.append('STOP')

	return cam, camera, cam_params


def GetDeviceList(systems, params):
	makes = GetMakeList(params)
	for m in range(len(makes)):
		cam = ImportCam(makes[m])
		system = systems[makes[m]]["system"]
		deviceList = cam.GetDeviceList(system)
		serials = [cam.GetSerialNumber(deviceList[i]) for i in range(len(deviceList))]
		systems[makes[m]]["serials"] = serials
		systems[makes[m]]["deviceList"] = deviceList
	return systems


def GetMakeList(params):
	if type(params["cameraMake"]) is list:
		cameraMakes = [params["cameraMake"][m] for m in range(len(params["cameraMake"]))]
	elif type(params["cameraMake"]) is str:
		cameraMakes = [params["cameraMake"]]
	makes = list(set(cameraMakes))
	return makes


def GrabData(cam_params):
	grabdata = {}
	# Each frame's number and timestamp, written to frametimes.npy as the
	# recording goes, about every second
	grabdata["frameTimes"] = frametimes.FrameTimes(
		os.path.join(cam_params["videoFolder"], cam_params["cameraName"], 'frametimes.npy'),
		cam_params["frameRate"])
	grabdata["cameraName"] = cam_params["cameraName"]
	grabdata["framesWithoutTimeStamp"] = 0

	# Calculate display rate
	if cam_params["displayFrameRate"] <= 0:
		grabdata["frameRatio"] = float('inf')
	elif cam_params["displayFrameRate"] > 0 and cam_params["displayFrameRate"] <= cam_params['frameRate']:
		grabdata["frameRatio"] = int(round(cam_params["frameRate"]/cam_params["displayFrameRate"]))
	else:
		grabdata["frameRatio"] = cam_params["frameRate"]

	# Calculate number of images and chunk length
	grabdata["numImagesToGrab"] = int(round(cam_params["recTimeInSec"]*cam_params["frameRate"]))
	grabdata["chunkLengthInFrames"] = int(round(cam_params["chunkLengthInSec"]*cam_params["frameRate"]))

	return grabdata


def StartGrabbing(camera, cam_params, cam):
	grabbing = cam.StartGrabbing(camera)
	if grabbing:
		print(cam_params["cameraName"], "ready to trigger.")
	return grabbing


def ReadTimeStamp(cam, grabResult, grabdata, frameNumber):
	# A frame whose timestamp can't be read (a FLIR frame without chunk data)
	# is still recorded, with NaN as its time: leaving it out would shift the
	# video against the trigger from there on
	try:
		return cam.GetTimeStamp(grabResult)
	except Exception as e:
		grabdata["framesWithoutTimeStamp"] += 1
		if grabdata["framesWithoutTimeStamp"] == 1:
			print('{}: could not read the timestamp of frame {} ({}). The frame is recorded, with NaN as its time.'\
				.format(grabdata["cameraName"], frameNumber, e))
		return np.nan


def CountFPS(grabdata, frameNumber, timeStamp):
	if frameNumber % grabdata["chunkLengthInFrames"] == 0:
		timeElapsed = timeStamp - grabdata["frameTimes"].first
		if not timeElapsed > 0:
			return # no rate yet (the first frame), or no time to count with
		fpsCount = round((frameNumber - 1) / timeElapsed, 1)
		print('{} collected {} frames at {} fps for {} sec.'\
			.format(grabdata["cameraName"], frameNumber, fpsCount, round(timeElapsed)))


def GrabFrames(cam_params, writeQueue, dispQueue, stopReadQueue, stopWriteQueue):
	# Open the camera object
	cam, camera, cam_params = OpenCamera(cam_params, stopWriteQueue)

	# Use Basler's default display window on Windows. Not supported on Linux
	if sys.platform=='win32' and cam_params["cameraMake"] == 'basler':
		dispQueue = cam.OpenPylonImageWindow(cam_params)

	# Create dictionary for appending frame number and timestamp information
	grabdata = GrabData(cam_params)

	# Start grabbing frames from the camera
	grabbing = StartGrabbing(camera, cam_params, cam)

	frameNumber = 0
	while(not stopReadQueue):
		grabResult = None
		try:
			# Grab image from camera buffer if available
			grabResult = cam.GrabFrame(camera, frameNumber)

			# Read the timestamp before the frame is queued and numbered, so that
			# the video, frameNumber and timeStamp always have one entry per frame
			timeStamp = ReadTimeStamp(cam, grabResult, grabdata, frameNumber + 1)

			# Append numpy array to writeQueue for writer to append to file
			img = cam.GetImageArray(grabResult)
			writeQueue.append(img)

			# Append timeStamp and frameNumber to grabdata
			frameNumber += 1
			grabdata['frameTimes'].Add(frameNumber, timeStamp) # first frame = 1

			# Display converted, downsampled image in the Window
			if frameNumber % grabdata["frameRatio"] == 0:
				img = cam.DisplayImage(cam_params, dispQueue, grabResult)

			CountFPS(grabdata, frameNumber, timeStamp)

			if frameNumber >= grabdata["numImagesToGrab"]:
				break

		except Exception as e:
			if cam_params["cameraDebug"]:
				logging.error('Caught exception at cameras/unicam.py GrabFrames: {}'.format(e))
			time.sleep(0.001)

		finally:
			# Release every grabbed frame, also one that failed above: a camera
			# whose buffers are never released stops sending frames
			if grabResult is not None:
				try:
					cam.ReleaseFrame(grabResult)
				except Exception as e:
					if cam_params["cameraDebug"]:
						logging.error('Caught exception at cameras/unicam.py ReleaseFrame: {}'.format(e))

	# Close the camaera, save metadata, and tell writer and display to close
	cam.CloseCamera(cam_params, camera)
	SaveMetadata(cam_params, grabdata)
	if not sys.platform=='win32' or not cam_params['cameraMake'] == 'basler':
		dispQueue.append('STOP')
	stopWriteQueue.append('STOP')


def SaveMetadata(cam_params, grabdata):
	full_folder_name = os.path.join(cam_params["videoFolder"], cam_params["cameraName"])

	times = grabdata["frameTimes"]

	try:
		# The last frames into frametimes.npy (its times count from the first
		# frame that has one: a frame whose timestamp couldn't be read has NaN)
		times.Close()
		if not times.count:
			print('{} saved no frames.'.format(cam_params["cameraName"]))
			return

		# Get the frame and time counts to save into metadata
		frame_count = times.lastFrameNumber
		time_count = float(times.last)
		fps_count = int(round(frame_count/time_count)) if time_count > 0 else 0 # one frame: no time between frames
		print('{} saved {} frames at {} fps.'.format(cam_params["cameraName"], frame_count, fps_count))
		if grabdata["framesWithoutTimeStamp"]:
			print('{}: {} of them have no timestamp (NaN in frametimes).'\
				.format(cam_params["cameraName"], grabdata["framesWithoutTimeStamp"]))

		meta = cam_params

		# Frame data, from the numpy file
		x = np.load(os.path.join(full_folder_name, 'frametimes.npy'))

		# Save parameters and recording metadata to csv spreadsheet, before the
		# .mat, so that a .mat that can't be written doesn't take it along
		csv_filename = os.path.join(full_folder_name, 'metadata.csv')
		meta['totalFrames'] = frame_count
		meta['totalTime'] = time_count
		if grabdata["framesWithoutTimeStamp"]:
			meta['framesWithoutTimeStamp'] = grabdata["framesWithoutTimeStamp"]

		# UTF-8 on every system: a name or path in any language can be written
		# and is read back the same anywhere
		with open(csv_filename, 'w', newline='', encoding='utf-8') as f:
			w = csv.writer(f, delimiter=',', quoting=csv.QUOTE_ALL)
			for row in meta.items():
				# Print items that are not objects or dicts
				if isinstance(row[1],(list,str,int,float)):
					w.writerow(row)

		# Also save frame data to MATLAB file. Written beside it and moved into
		# place once whole, so that a killed write leaves no part of a .mat
		mat_filename = os.path.join(full_folder_name, 'frametimes.mat')
		matdata = {};
		matdata['frameNumber'] = x[0].astype(np.int64) # integers, as they were
		matdata['timeStamp'] = x[1]
		try:
			with open(mat_filename + '.tmp', 'wb') as f:
				sio.savemat(f, matdata, do_compression=True)
			os.replace(mat_filename + '.tmp', mat_filename)
		finally:
			if os.path.exists(mat_filename + '.tmp'):
				os.remove(mat_filename + '.tmp')

		print('Saved metadata for {}.'.format(cam_params['cameraName']))

	except Exception as e:
		logging.error('Caught exception: {}'.format(e))


def CloseSystems(systems, params):
	print('Closing systems...')
	makes = GetMakeList(params)
	for m in range(len(makes)):
		cam = ImportCam(makes[m])
		cam.CloseSystem(systems[makes[m]]["system"], systems[makes[m]]["deviceList"])
	print('Exiting campy...')
