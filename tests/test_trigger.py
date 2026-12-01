"""The trigger Arduino: campy checks it answers, starts it once, and stops what it started."""

import os, queue, sys, time

import pytest

from campy import configurator
from campy.cameras import unicam
from campy.trigger import arduino, trigger

needs_pty = pytest.mark.skipif(sys.platform == "win32", reason="the fake Arduino needs a pseudo-terminal")


def params(**kw):
	p = configurator.DefaultParams()
	p.update(startArduino=True, triggerController="arduino", frameRate=20, digitalPins=[2, 3])
	p.update(kw)
	p.setdefault("cameraNames", ["Camera%s" % n for n in range(p["numCams"])])
	return p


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


class FakeSerial:
	# Records what campy opens and writes, instead of a serial port
	opened = []

	def __init__(self, port=None, baudrate=None, timeout=None, fail_write=False):
		FakeSerial.opened.append(port)
		self.written, self.closed, self.fail_write = [], False, fail_write

	def write(self, data):
		if self.fail_write:
			raise OSError(5, "Input/output error")
		self.written.append(data.decode())

	def close(self):
		self.closed = True


# ------------------------------------------------------------------ the check

@needs_pty
def test_the_check_hears_the_sketch_answer(board):
	b = board()
	systems = trigger.OpenTriggers({}, params(serialPort=b.port))
	try:
		assert "serial" in systems and "serialCheckedAt" in systems
		assert b.commands[0][1:] == ([2, 3], 0.0) # the stop command, so nothing pulses yet
		assert b.pulsing == []
	finally:
		systems["serial"].close()


@needs_pty
def test_the_check_resends_to_a_board_that_is_resetting(board):
	# An Uno resets when its port opens and misses what comes meanwhile
	b = board()
	b.reboot(boot_s=1.5)
	t0 = time.monotonic()
	systems = trigger.OpenTriggers({}, params(serialPort=b.port))
	systems["serial"].close()
	assert 1.5 < time.monotonic() - t0 < 6
	assert b.said().count("2,2,3,-1") >= 2


@needs_pty
def test_the_check_waits_out_a_board_busy_with_an_earlier_command(board):
	# The sketch throws away commands for ~5 s after each one (e.g. the last run's stop)
	b = board()
	os.write(b.slave, b"1,7,-1")
	time.sleep(1.5) # it has answered, and waits 4 s
	t0 = time.monotonic()
	systems = trigger.OpenTriggers({}, params(serialPort=b.port))
	systems["serial"].close()
	assert [c[1] for c in b.commands] == [[7], [2, 3]]
	assert 2.5 < time.monotonic() - t0 < arduino.CHECK_TIMEOUT_S


@needs_pty
def test_a_board_that_never_answers_stops_campy(board, monkeypatch):
	monkeypatch.setattr(arduino, "CHECK_TIMEOUT_S", 1.5)
	b = board(answer=False)
	with pytest.raises(trigger.TriggerError) as e:
		trigger.OpenTriggers({}, params(serialPort=b.port))
	assert "The trigger Arduino on {} did not answer (no reply to the stop command 2,2,3,-1 within 1.5 s)".format(b.port) in str(e.value)
	assert "Unplug its USB cable" in str(e.value)


def test_a_port_that_does_not_open_stops_campy():
	with pytest.raises(trigger.TriggerError) as e:
		trigger.OpenTriggers({}, params(serialPort="/dev/no-such-port"))
	assert "Could not open the trigger Arduino's serial port /dev/no-such-port (serialPort)" in str(e.value)


@needs_pty
def test_ctrl_c_stops_the_check_at_once(board):
	b = board(answer=False)
	t0 = time.monotonic()
	with pytest.raises(trigger.TriggerError) as e:
		trigger.OpenTriggers({}, params(serialPort=b.port), interrupted=lambda: time.monotonic() - t0 > 0.3)
	assert time.monotonic() - t0 < 1
	assert "Stopped (Ctrl-C) while checking the trigger Arduino" in str(e.value)


def test_an_answer_about_another_frame_rate_does_not_count():
	assert arduino.ANSWER.search("Frame rate set to: 0.00 fps.")
	assert not arduino.ANSWER.search("Frame rate set to: 0.50 fps.")
	assert not arduino.ANSWER.search("Frame rate set to: 20.00 fps.")


# ------------------------------------------------------------------ start and stop

@needs_pty
def test_start_waits_until_the_sketch_takes_commands_again(board):
	b = board()
	p = params(serialPort=b.port)
	systems = trigger.OpenTriggers({}, p)
	try:
		assert trigger.WaitToStart(systems, p)
		assert time.monotonic() >= systems["serialCheckedAt"] + arduino.START_AFTER_CHECK_S
		trigger.StartTriggers(systems, p)
		time.sleep(1.5) # the sketch's 1 s wait for one more digit
		assert b.commands[-1][1:] == ([2, 3], 20.0)
	finally:
		trigger.StopTriggers(systems, p)


@needs_pty
def test_a_start_sent_too_soon_after_the_check_is_lost(board, monkeypatch):
	# Why WaitToStart waits: the sketch drops it (and the cameras would wait for ever)
	monkeypatch.setattr(arduino, "START_AFTER_CHECK_S", 3.0)
	b = board()
	p = params(serialPort=b.port)
	systems = trigger.OpenTriggers({}, p)
	try:
		trigger.WaitToStart(systems, p)
		trigger.StartTriggers(systems, p)
		time.sleep(4)
		assert [c[2] for c in b.commands] == [0.0]
	finally:
		systems["serial"].close()


def test_ctrl_c_while_waiting_to_start_does_not_start():
	systems = {"serialCheckedAt": time.monotonic()}
	t0 = time.monotonic()
	assert not arduino.WaitToStart(systems, interrupted=lambda: time.monotonic() - t0 > 0.2)
	assert time.monotonic() - t0 < 1


def test_one_digital_pin_without_a_list():
	s = FakeSerial()
	systems = arduino.StartTriggers({"serial": s}, params(digitalPins=2))
	assert s.written == ["1,2,20"]
	arduino.StopTriggers(systems)
	assert s.written == ["1,2,20", "1,2,-1"] and s.closed


def test_a_start_that_fails_is_not_stopped_later(capsys):
	s = FakeSerial(fail_write=True)
	systems = arduino.StartTriggers({"serial": s}, params(serialPort="COM9"))
	assert "serialCommand" not in systems
	assert "Could not start the trigger on COM9" in capsys.readouterr().out
	s.fail_write = False
	arduino.StopTriggers(systems)
	assert s.written == [] and s.closed


def test_stop_without_a_start_is_harmless():
	# Used to raise KeyError: 'serialCommand' (or 'serial')
	arduino.StopTriggers({})
	s = FakeSerial()
	arduino.StopTriggers({"serial": s})
	assert s.written == [] and s.closed


@pytest.mark.parametrize("controller", ["none", "None", None])
def test_trigger_controller_none_leaves_the_serial_port_alone(controller, monkeypatch):
	FakeSerial.opened = []
	monkeypatch.setattr(arduino.serial, "Serial", FakeSerial)
	monkeypatch.setattr(arduino.time, "sleep", lambda s: None)
	p = params(triggerController=controller)
	systems = trigger.StartTriggers({}, p)
	trigger.StopTriggers(systems, p)
	assert FakeSerial.opened == []
	assert not trigger.DrivesTrigger(p)
	assert trigger.DrivesTrigger(params(triggerController="arduino"))
	assert not trigger.DrivesTrigger(params(startArduino=False))


# ------------------------------------------------------------------ waiting for the cameras

class Result:
	# Stands in for the pool's AsyncResult
	def __init__(self, done=False):
		self.done = done

	def ready(self):
		return self.done


def test_waits_for_every_camera(capsys):
	q = queue.Queue()
	q.put((1, "Camera1", True, ""))
	q.put((0, "Camera0", True, ""))
	ready, missing = unicam.WaitForCameras(q, params(numCams=2), Result())
	assert sorted(ready) == ["Camera0", "Camera1"] and missing == {}
	assert "All 2 cameras are ready." in capsys.readouterr().out


def test_a_camera_that_fails_to_open_is_named(capsys):
	q = queue.Queue()
	q.put((0, "Camera0", True, ""))
	q.put((1, "Camera1", False, "failed to open: no such device"))
	ready, missing = unicam.WaitForCameras(q, params(numCams=2), Result())
	assert ready == ["Camera0"] and missing == {"Camera1": "failed to open: no such device"}
	assert "1 of 2 cameras are ready. Not ready: Camera1 (failed to open: no such device)." in capsys.readouterr().out


def test_waits_no_longer_than_ready_timeout():
	q = queue.Queue()
	q.put((0, "Camera0", True, ""))
	t0 = time.monotonic()
	ready, missing = unicam.WaitForCameras(q, params(numCams=2, readyTimeoutSec=0.5), Result())
	assert 0.4 < time.monotonic() - t0 < 2
	assert missing == {"Camera1": "not ready after 0.5 s (readyTimeoutSec)"}


def test_stops_waiting_when_the_cameras_stop_or_on_ctrl_c():
	for result, interrupted in ((Result(done=True), lambda: False), (Result(), lambda: True)):
		t0 = time.monotonic()
		ready, missing = unicam.WaitForCameras(queue.Queue(), params(numCams=2), result, interrupted)
		assert time.monotonic() - t0 < 1
		assert ready == [] and set(missing.values()) == {"stopped before it was ready"}


def test_a_camera_process_reports_only_when_asked():
	cam = {"n_cam": 3, "cameraName": "Camera3"}
	unicam.SignalReady(cam) # no queue (not started by campy.Main): nothing happens
	q = queue.Queue()
	unicam.readyQueue = q
	try:
		unicam.SignalReady(cam, False, "why")
		assert q.get_nowait() == (3, "Camera3", False, "why")
	finally:
		unicam.readyQueue = None
