"""A FLIR camera's frame rate and USB throughput limit, against stand-ins for PySpin and the camera."""

import importlib
import sys
import types

import pytest

FRAME_BYTES = 1280 * 1024 # Mono8


class SpinError(Exception):
	pass


class Node:
	# One node of a FakeCamera: its value comes from, and goes to, the camera
	def __init__(self, get, set=None, writable=lambda: True, limits=None, step=1):
		self.get, self.set, self.can_write, self.limits, self.step = get, set, writable, limits, step

	def writable(self):
		return self.set is not None and self.can_write()

	def GetValue(self):
		return self.get()

	def SetValue(self, value):
		if not self.writable():
			raise SpinError("AccessException: node is not writable")
		if self.limits and not self.limits()[0] <= value <= self.limits()[1]:
			raise SpinError("OutOfRangeException: {} is outside {}".format(value, self.limits()))
		self.set(value)

	def GetMin(self):
		return self.limits()[0]

	def GetMax(self):
		return self.limits()[1]

	def GetInc(self):
		return self.step


class Entry:
	def __init__(self, symbolic, value):
		self.symbolic, self.value = symbolic, value

	def GetSymbolic(self):
		return self.symbolic

	def GetValue(self):
		return self.value


class Enumeration:
	def __init__(self, camera, attr, symbolics):
		self.camera, self.attr = camera, attr
		self.entries = [Entry(s, i) for i, s in enumerate(symbolics)]

	def writable(self):
		return True

	def GetCurrentEntry(self):
		return self.GetEntryByName(getattr(self.camera, self.attr))

	def GetEntryByName(self, name):
		return next((e for e in self.entries if e.symbolic == name), None)

	def SetIntValue(self, value):
		setattr(self.camera, self.attr, self.entries[value].symbolic)


class FakeCamera:
	"""
	A Blackfly S BFS-U3-13Y3M at 1280x1024 Mono8, as it behaved with PySpin
	4.4: AcquisitionFrameRate can be written only while
	AcquisitionFrameRateEnable is on, and refuses a value outside its range;
	its maximum follows the USB throughput limit but not the exposure; it only
	caps the rate, so a long exposure holds the camera below it
	(AcquisitionResultingFrameRate: 49.75 fps at 20 ms); and while the switch
	is off, AcquisitionFrameRate reads as the most the sensor and link allow.
	legacy=True is an older Point Grey model (Grasshopper3, Chameleon3):
	AcquisitionFrameRateEnabled, and AcquisitionFrameRateAuto, which must be
	Off before the rate can be set, and no AcquisitionResultingFrameRate.
	"""
	SENSOR_FPS = 170.2074 # its readout at 1280x1024
	MAX_SETTING = 170.5977 # AcquisitionFrameRate's maximum at 380 MB/s
	EXPOSURE_OVERHEAD_US = 102 # 19998 us exposures came out at 49.75 fps

	def __init__(self, legacy=False, enabled=False, rate=None, exposure=1500.0, link=380000000, auto="Continuous",
			link_step=1):
		self.legacy, self.enabled, self.exposure, self.link, self.auto = legacy, enabled, exposure, link, auto
		self.rate = rate if rate is not None else self.SENSOR_FPS
		self.writes = []
		self.calls = []
		switch = "AcquisitionFrameRateEnabled" if legacy else "AcquisitionFrameRateEnable"
		self.nodes = {
			switch: Node(lambda: self.enabled, self.switch),
			"AcquisitionFrameRate": Node(lambda: self.rate if self.enabled else self.uncapped(),
				lambda v: self.write("rate", v * 0.999976), # its own step: 80 is set as 79.998
				writable=lambda: self.enabled and (not legacy or self.auto == "Off"),
				limits=lambda: (1.0, self.highest())),
			"ExposureTime": Node(lambda: self.exposure),
			"PayloadSize": Node(lambda: FRAME_BYTES),
			"DeviceLinkThroughputLimit": Node(lambda: self.link, lambda v: self.write("link", v),
				limits=lambda: (0, 500000000), step=link_step),
			}
		if legacy:
			self.nodes["AcquisitionFrameRateAuto"] = Enumeration(self, "auto", ["Off", "Continuous"])
		else:
			self.nodes["AcquisitionResultingFrameRate"] = Node(self.resulting)

	def write(self, attr, value):
		self.writes.append(attr)
		setattr(self, attr, value)

	def switch(self, on):
		if on and not self.enabled:
			self.rate = self.uncapped()
		self.write("enabled", on)

	def uncapped(self):
		# AcquisitionFrameRate while the switch is off
		return min(self.SENSOR_FPS, self.link / FRAME_BYTES)

	def highest(self):
		return min(self.MAX_SETTING, self.link / FRAME_BYTES)

	def ceiling(self):
		# The rate without a cap: sensor readout, USB link and exposure
		return min(self.SENSOR_FPS, self.link / FRAME_BYTES, 1e6 / (self.exposure + self.EXPOSURE_OVERHEAD_US))

	def resulting(self):
		return min(self.ceiling(), self.rate) if self.enabled else self.ceiling()

	def GetNodeMap(self):
		return self

	def GetNode(self, name):
		return self.nodes.get(name)

	def DeInit(self):
		self.calls.append("DeInit")

	def EndAcquisition(self):
		self.calls.append("EndAcquisition")


def FakePySpin():
	spin = types.ModuleType("PySpin")
	for kind in ("CBooleanPtr", "CFloatPtr", "CIntegerPtr", "CEnumerationPtr"):
		setattr(spin, kind, lambda node: node)
	spin.IsAvailable = lambda node: node is not None
	spin.IsReadable = lambda node: node is not None
	spin.IsWritable = lambda node: node is not None and node.writable()
	spin.SpinnakerException = SpinError
	return spin


@pytest.fixture
def flir(monkeypatch):
	monkeypatch.setitem(sys.modules, "PySpin", FakePySpin())
	monkeypatch.delitem(sys.modules, "campy.cameras.flir", raising=False)
	module = importlib.import_module("campy.cameras.flir")
	# LoadSettings' other steps drive the camera through QuickSpin, which the
	# stand-in does not have: here they do nothing
	monkeypatch.setattr(module, "ConfigureTrigger", lambda camera, cam_params: cam_params)
	monkeypatch.setattr(module, "ConfigureCustomImageSettings", lambda camera, cam_params: cam_params)
	yield module
	sys.modules.pop("campy.cameras.flir", None)


def params(**values):
	cam = {"cameraName": "Camera0", "cameraTrigger": "None", "frameRate": 80, "cameraLinkLimitMBps": "auto"}
	cam.update(values)
	return cam


@pytest.fixture(params=["Blackfly S", "Grasshopper3"])
def legacy(request):
	return request.param == "Grasshopper3"


# ------------------------------------------------------------------ frame rate

def test_free_run_runs_at_frame_rate(flir, legacy, capsys):
	# upstream's configs/campy_config_1cam_flir.yaml: free-running at 80 fps
	camera = FakeCamera(legacy=legacy)
	cam = flir.LoadSettings(camera, params())
	assert camera.enabled and camera.rate == pytest.approx(80, abs=0.01)
	assert cam["resultingFrameRate"] == pytest.approx(80, abs=0.01)
	assert "Frame rate set to 79.998 fps (free-running)" in capsys.readouterr().out
	if legacy:
		assert camera.auto == "Off"


@pytest.mark.parametrize("trigger", ["None", "none", "NONE", None])
def test_no_trigger_is_free_running(flir, trigger):
	assert flir.FreeRuns(params(cameraTrigger=trigger))


@pytest.mark.parametrize("trigger", ["Line0", "Line3", "software"])
def test_triggered_camera_without_a_cap_is_left_alone(flir, legacy, trigger):
	camera = FakeCamera(legacy=legacy)
	cam = flir.LoadSettings(camera, params(cameraTrigger=trigger))
	assert camera.writes == [] and not camera.enabled
	assert "resultingFrameRate" not in cam and "frameRateFound" not in cam


def test_triggered_camera_has_a_cap_turned_off(flir, legacy, capsys):
	# A cap would drop triggers that come faster than it
	camera = FakeCamera(legacy=legacy, enabled=True, rate=30.0, auto="Off")
	cam = flir.LoadSettings(camera, params(cameraTrigger="Line3"))
	assert camera.writes == ["enabled"] and not camera.enabled
	assert "Frame rate cap turned off" in capsys.readouterr().out
	flir.RestoreFrameRate(camera, cam)
	assert not camera.enabled


def test_a_killed_run_does_not_hold_the_next_triggered_run_back(flir, legacy):
	# A free-running run that dies before CloseCamera leaves the camera capped at its frameRate
	camera = FakeCamera(legacy=legacy)
	flir.LoadSettings(camera, params(frameRate=30))
	assert camera.enabled and camera.rate == pytest.approx(30, abs=0.01)
	# The next run is triggered, faster than that cap
	flir.LoadSettings(camera, params(cameraTrigger="Line3", frameRate=100))
	assert not camera.enabled


def test_rate_and_link_are_set_after_the_frame_size(flir, monkeypatch):
	# The most the camera can do depends on its frame size and pixel format
	camera = FakeCamera()
	order = []
	monkeypatch.setattr(flir, "ConfigureCustomImageSettings", lambda camera, cam: order.append("image") or cam)
	monkeypatch.setattr(flir, "ConfigureLinkLimit", lambda camera, cam: order.append("link") or cam)
	monkeypatch.setattr(flir, "ConfigureFrameRate", lambda camera, cam: order.append("rate") or cam)
	flir.LoadSettings(camera, params())
	assert order == ["image", "link", "rate"]


def test_a_long_exposure_holds_it_below_frame_rate(flir, capsys):
	camera = FakeCamera(exposure=19998.0)
	cam = flir.ConfigureFrameRate(camera, params())
	assert camera.rate == pytest.approx(80, abs=0.01) # the cap is set; the exposure holds it back
	assert cam["resultingFrameRate"] == 49.751
	assert capsys.readouterr().out.strip() == (
		"Camera0: free-running at 49.8 fps, not frameRate 80: its exposure, 19998 us (cameraExposureTimeInUs), "
		"is longer than a frame at 80 fps. Its video will still say 80 fps.")


def test_a_slow_usb_link_campy_is_told_to_keep(flir, capsys):
	camera = FakeCamera(link=43000000)
	cam = flir.LoadSettings(camera, params(cameraLinkLimitMBps="None"))
	assert camera.link == 43000000
	assert cam["resultingFrameRate"] == pytest.approx(43000000 / FRAME_BYTES, abs=0.01)
	assert ("Camera0: free-running at 32.8 fps, not frameRate 80: its USB link is limited to 43 MB/s "
		"(cameraLinkLimitMBps), and its frames at 80 fps need 105 MB/s.") in capsys.readouterr().out


def test_faster_than_the_sensor(flir, capsys):
	camera = FakeCamera()
	flir.ConfigureFrameRate(camera, params(frameRate=200))
	assert camera.rate == pytest.approx(FakeCamera.MAX_SETTING, rel=1e-4)
	assert "not frameRate 200: that is the most its sensor reads out" in capsys.readouterr().out


def test_slower_than_the_camera_goes(flir, capsys):
	camera = FakeCamera()
	cam = flir.ConfigureFrameRate(camera, params(frameRate=0.5))
	assert cam["resultingFrameRate"] == pytest.approx(1.0, abs=0.001)
	assert "that is the slowest it free-runs at" in capsys.readouterr().out


def test_a_camera_without_frame_rate_control(flir, capsys):
	camera = FakeCamera()
	del camera.nodes["AcquisitionFrameRateEnable"]
	cam = flir.ConfigureFrameRate(camera, params())
	assert "resultingFrameRate" not in cam and "frameRateFound" not in cam
	assert "it free-runs at its own rate, not at frameRate 80" in capsys.readouterr().out
	flir.CloseCamera(cam, camera)
	assert camera.calls == ["EndAcquisition", "DeInit"]


@pytest.mark.parametrize("found", [{"enabled": False}, {"enabled": True, "rate": 59.9947}])
def test_closing_puts_back_what_it_found(flir, legacy, found):
	camera = FakeCamera(legacy=legacy, **found)
	cam = flir.LoadSettings(camera, params())
	assert camera.enabled and camera.rate == pytest.approx(80, abs=0.01)
	flir.CloseCamera(cam, camera)
	assert camera.calls == ["EndAcquisition", "DeInit"]
	assert camera.enabled == found["enabled"]
	if found["enabled"]:
		assert camera.rate == pytest.approx(59.9947, abs=0.01)
	if legacy:
		assert camera.auto == "Continuous"


# ------------------------------------------------------------------ USB throughput limit

def test_auto_raises_a_link_too_slow_for_frame_rate(flir, capsys):
	# A Blackfly S left plugged in through a computer restart came up at 43 MB/s
	camera = FakeCamera(link=43000000)
	cam = flir.LoadSettings(camera, params())
	assert camera.link == pytest.approx(FRAME_BYTES * 80 * 1.1, abs=1) # what 80 fps needs, plus 10%
	assert cam["resultingFrameRate"] == pytest.approx(80, abs=0.01)
	out = capsys.readouterr().out
	assert "USB throughput limit set to 115 MB/s (it was 43)" in out and "Frame rate set to 79.998 fps" in out


@pytest.mark.parametrize("link", [380000000, 120000000])
def test_auto_keeps_a_limit_that_is_enough(flir, link):
	# A lower limit can be on purpose (cameras sharing a USB bus): 80 fps of these frames need 105 MB/s
	camera = FakeCamera(link=link)
	flir.LoadSettings(camera, params())
	assert camera.link == link and "link" not in camera.writes


def test_auto_raises_a_limit_just_short_of_enough(flir):
	# 110 MB/s is above the 105 the frames need, but inside the 10% margin
	camera = FakeCamera(link=110000000)
	flir.LoadSettings(camera, params())
	assert camera.link > 115000000


def test_auto_rounds_up_to_the_cameras_step(flir):
	camera = FakeCamera(link=43000000, link_step=16000)
	flir.ConfigureLinkLimit(camera, params())
	assert camera.link % 16000 == 0 and FRAME_BYTES * 80 * 1.1 <= camera.link < FRAME_BYTES * 80 * 1.1 + 16000


@pytest.mark.parametrize("setting, expected", [(200, 200000000), ("150", 150000000), (2.5, 2500000),
	(900, 500000000)])
def test_a_number_sets_the_limit(flir, setting, expected):
	# In MB/s, within the camera's range
	camera = FakeCamera()
	flir.ConfigureLinkLimit(camera, params(cameraLinkLimitMBps=setting))
	assert camera.link == expected


def test_a_number_already_set(flir, capsys):
	camera = FakeCamera(link=100000000)
	flir.ConfigureLinkLimit(camera, params(cameraLinkLimitMBps=100))
	assert camera.writes == [] and capsys.readouterr().out == ""


@pytest.mark.parametrize("setting", ["None", "none", None])
def test_none_leaves_the_limit(flir, setting):
	camera = FakeCamera(link=43000000)
	flir.ConfigureLinkLimit(camera, params(cameraLinkLimitMBps=setting))
	assert camera.link == 43000000 and camera.writes == []


def test_a_camera_without_a_link_limit(flir):
	camera = FakeCamera()
	del camera.nodes["DeviceLinkThroughputLimit"]
	assert flir.ConfigureLinkLimit(camera, params())["cameraName"] == "Camera0"
	assert camera.writes == []


def test_triggered_camera_gets_the_link_it_needs(flir):
	# The trigger sets the rate, but its frames still have to fit the link
	camera = FakeCamera(link=43000000)
	flir.LoadSettings(camera, params(cameraTrigger="Line3", frameRate=60))
	assert camera.link == pytest.approx(FRAME_BYTES * 60 * 1.1, abs=1) and camera.writes == ["link"]


def test_a_recording_leaves_the_raised_link(flir):
	camera = FakeCamera(link=43000000)
	flir.CloseCamera(flir.LoadSettings(camera, params()), camera)
	assert camera.link > 115000000


# ------------------------------------------------------------------ the setting

def test_the_setting_in_a_config_and_on_the_command_line(monkeypatch, tmp_path):
	from argparse import ArgumentParser
	from campy import configurator
	assert configurator.DefaultParams()["cameraLinkLimitMBps"] == "auto"
	config = tmp_path / "config.yaml"
	config.write_text('numCams: 1\ncameraMake: "flir"\ncameraLinkLimitMBps: 200\n')
	monkeypatch.setattr(sys, "argv", ["campy-acquire", str(config)])
	assert configurator.CombineConfigAndClargs(configurator.ParseClargs(ArgumentParser()))["cameraLinkLimitMBps"] == 200
	monkeypatch.setattr(sys, "argv", ["campy-acquire", str(config), "--cameraLinkLimitMBps", "'None'"])
	assert configurator.CombineConfigAndClargs(configurator.ParseClargs(ArgumentParser()))["cameraLinkLimitMBps"] == "None"
