"""
Module for Python Serial communication with Arduino microcontroller to control trigger rate
Compile campy/trigger/trigger.ino to operate
Inputs (from config.yaml -> params):
	frameRate: rate in frames/sec to trigger
	serialPort: COM port on PC for Arduino, e.g. 'COM3'
	digitalPins: pin ID, or list of pin IDs, to send the triggers on
Before any camera starts, campy checks that the Arduino answers (OpenTriggers).
It sends the frame rate (StartTriggers) once every camera is grabbing.
"""

import re, serial
import time, logging


# The check: campy sends the stop command (frame rate -1) until trigger.ino
# answers "Frame rate set to: 0.00 fps.". An Arduino that resets when its port
# opens (Uno, Nano), or is still busy with an earlier command (below), drops
# commands unanswered, so campy sends it again every RESEND_S: more than the
# sketch's 1 s wait for another digit, so two tries never run together.
CHECK_TIMEOUT_S = 10.0
RESEND_S = 1.5
ANSWER = re.compile(r"Frame rate set to: 0(\.0+)?(?![\d.])")

# After each command, trigger.ino waits up to 1 s for another digit, then 4 s
# (ResetTimer), then throws away whatever came meanwhile. So the start command
# goes out this long after the check's answer, or the sketch never sees it.
START_AFTER_CHECK_S = 5.5


class TriggerError(Exception):
	pass


def Pins(params):
	# digitalPins can be one pin (digitalPins: 2) or a list of pins
	pins = params["digitalPins"]
	return list(pins) if isinstance(pins, (list, tuple)) else [pins]


def Command(pins, frameRate):
	# Serialize pin length, IDs, and frame rate to a single string
	return ",".join(str(item) for item in [len(pins)] + pins + [frameRate])


def OpenTriggers(systems, params, interrupted=lambda: False):
	"""
	Open the Arduino's serial port and check that it answers, before any
	camera starts. Raises TriggerError, saying what to do, if it does not,
	or if interrupted (Ctrl-C) meanwhile.
	"""
	port = params["serialPort"]
	again = "Unplug its USB cable and plug it back in (or power-cycle it), then run campy again."
	try:
		connection = serial.Serial(port=port, baudrate=115200, timeout=0.1)
	except Exception as e:
		raise TriggerError("Could not open the trigger Arduino's serial port {} (serialPort): {}. "
			"Check that it is plugged in, that serialPort names it, and that no other program "
			"(the Arduino IDE's Serial Monitor, another campy) has it open.".format(port, e))
	print("Checking the trigger Arduino on {}...".format(port), flush=True)
	try:
		systems["serialCheckedAt"] = Check(connection, Command(Pins(params), -1), interrupted=interrupted)
	except Exception as e:
		connection.close()
		if interrupted():
			raise TriggerError("Stopped (Ctrl-C) while checking the trigger Arduino on {}, "
				"before any camera started: nothing was recorded.".format(port))
		raise TriggerError("The trigger Arduino on {} did not answer ({}). {}".format(port, e, again))
	systems["serial"] = connection
	print("Arduino on port {} answered.".format(port), flush=True)
	return systems


def Check(connection, command, timeout=None, resend=None, interrupted=lambda: False):
	# Send the stop command until the sketch answers it, and return when it did
	# (time.monotonic). Ctrl-C (interrupted) stops it within one read's timeout.
	timeout = CHECK_TIMEOUT_S if timeout is None else timeout
	resend = RESEND_S if resend is None else resend
	connection.reset_input_buffer() # what it said before campy asked
	t0 = time.monotonic()
	sent, heard = None, ""
	while True:
		if interrupted():
			raise TriggerError("interrupted")
		now = time.monotonic()
		if sent is None or now - sent >= resend:
			if now - t0 >= timeout:
				raise TriggerError("no reply to the stop command {} within {:g} s".format(command, timeout))
			connection.write(command.encode())
			sent = now
		heard = (heard + connection.read(256).decode("ascii", "replace"))[-1000:]
		if ANSWER.search(heard):
			return time.monotonic()


def WaitToStart(systems, interrupted=lambda: False):
	# Wait until the sketch takes commands again, START_AFTER_CHECK_S after
	# the check's answer. False if interrupted (Ctrl-C) meanwhile.
	if "serialCheckedAt" not in systems:
		return True
	while time.monotonic() < systems["serialCheckedAt"] + START_AFTER_CHECK_S:
		if interrupted():
			return False
		time.sleep(0.02)
	return True


def StartTriggers(systems, params):
	if "serial" not in systems:
		return systems
	pins = Pins(params)
	try:
		# Send command string
		systems["serial"].write(Command(pins, params["frameRate"]).encode())
	except Exception as e:
		print("Could not start the trigger on {}: {}. The cameras will get no frames: stop campy (Ctrl-C), "
			"check the Arduino's USB cable, and run campy again.".format(params["serialPort"], e), flush=True)
		return systems

	# Only once it went out: StopTriggers stops what was started
	systems["serialCommand"] = [len(pins)] + pins + [params["frameRate"]]
	print("Arduino on port {} is triggering pins {} at {} fps."\
		.format(params["serialPort"], pins, params["frameRate"]), flush=True)
	return systems


def StopTriggers(systems):
	if "serial" not in systems:
		return
	print("Closing serial connection...")

	try:
		# Repeat the same Pyserial command, except encode frame rate as "-1"
		# (only if the trigger started)
		if "serialCommand" in systems:
			serialList = list(systems["serialCommand"])
			serialList[-1] = -1
			serialString = ",".join(str(item) for item in serialList)
			systems["serial"].write(serialString.encode())
	finally:
		# Close connection
		systems["serial"].close()
