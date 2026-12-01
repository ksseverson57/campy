"""
Trigger nexus
"""

import logging
from campy.trigger.arduino import TriggerError

def ImportTrigger(params):
	if params["triggerController"] == "Arduino" or params["triggerController"] == "arduino":
		import campy.trigger.arduino as trigger
	elif params["triggerController"] == "None" or params["triggerController"] == "none":
		import campy.trigger.arduino as trigger
	else:
		print('The microcontroller you have selected is not supported.')
	return trigger


def DrivesTrigger(params):
	# campy drives the trigger itself: startArduino True, and a triggerController
	# other than "None" or "none"
	return bool(params["startArduino"]) and str(params["triggerController"]).lower() != "none"


def OpenTriggers(systems, params, interrupted=lambda: False):
	# Raises TriggerError if the trigger does not answer, or if interrupted
	# (Ctrl-C) meanwhile: no camera should start then
	if DrivesTrigger(params):
		systems = ImportTrigger(params).OpenTriggers(systems, params, interrupted)
	return systems


def WaitToStart(systems, params, interrupted=lambda: False):
	# Until the trigger takes the start command; False if interrupted meanwhile
	if DrivesTrigger(params):
		return ImportTrigger(params).WaitToStart(systems, interrupted)
	return True


def StartTriggers(systems, params):
	if DrivesTrigger(params):
		systems = ImportTrigger(params).StartTriggers(systems, params)
	return systems


def StopTriggers(systems, params):
	if DrivesTrigger(params):
		ImportTrigger(params).StopTriggers(systems)
