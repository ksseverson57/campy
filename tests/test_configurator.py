"""
How campy reads its config file and command line (campy.configurator).
No cameras needed: each test writes a config, sets sys.argv as campy-acquire
would get it, and checks the params campy would record with.
"""

import ast, os, sys, warnings
import pytest
import yaml
from campy import configurator
from campy.cameras import unicam

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def Params(tmp_path, monkeypatch, config, *args):
	# The params campy-acquire <config> <args> would record with
	path = tmp_path / "config.yaml"
	path.write_text(yaml.safe_dump(config) if isinstance(config, dict) else config)
	monkeypatch.setattr(sys, "argv", ["campy-acquire", str(path)] + list(args))
	monkeypatch.delenv("IMAGEIO_FFMPEG_EXE", raising=False)
	return configurator.ConfigureParams()


def CamParams(params, n_cam, monkeypatch):
	# What one camera process gets, with a fake device list instead of a camera SDK
	systems = {"basler": {"deviceList": ["dev0", "dev1", "dev2"], "serials": ["sn0", "sn1", "sn2"]}}
	monkeypatch.setattr(unicam, "LoadDevice", lambda systems, params, cam_params: cam_params)
	return configurator.ConfigureCamParams(systems, dict(params), n_cam)


# Command line

def test_bool_options_read_false_as_false(tmp_path, monkeypatch):
	config = {"numCams": 1, "startArduino": True, "cameraDebug": True, "disableGamma": True}
	params = Params(tmp_path, monkeypatch, config,
		"--startArduino", "False", "--cameraDebug", "False", "--disableGamma", "False")
	assert params["startArduino"] is False
	assert params["cameraDebug"] is False
	assert params["disableGamma"] is False
	params = Params(tmp_path, monkeypatch, {"numCams": 1}, "--startArduino", "True")
	assert params["startArduino"] is True


def test_bool_option_refuses_other_words(tmp_path, monkeypatch):
	with pytest.raises(SystemExit):
		Params(tmp_path, monkeypatch, {"numCams": 1}, "--startArduino", "maybe")


def test_text_options_need_no_inner_quotes(tmp_path, monkeypatch):
	params = Params(tmp_path, monkeypatch, {"numCams": 1},
		"--codec", "h265", "--cameraTrigger", "Line3", "--cameraSettings", "./configs/rgb24.pfs")
	assert params["codec"] == "h265"
	assert params["cameraTrigger"] == "Line3"
	assert params["cameraSettings"] == "./configs/rgb24.pfs"


def test_old_quoted_forms_still_work(tmp_path, monkeypatch):
	params = Params(tmp_path, monkeypatch, {"numCams": 2},
		"--codec", "'h265'", "--cameraNames", "['Top', 'Side']", "--cameraSettings", "'./configs/rgb24.pfs'")
	assert params["codec"] == "h265"
	assert params["cameraNames"] == ["Top", "Side"]
	assert params["cameraSettings"] == "./configs/rgb24.pfs"


def test_none_on_command_line_sets_none(tmp_path, monkeypatch):
	# "None" is the value campy compares against; it used to be dropped as not given
	params = Params(tmp_path, monkeypatch, {"numCams": 1, "cameraTrigger": "Line3"}, "--cameraTrigger", "None")
	assert params["cameraTrigger"] == "None"


def test_command_line_values_get_the_range_check(tmp_path, monkeypatch):
	params = Params(tmp_path, monkeypatch, {"numCams": 1}, "--frameRate", "0", "--displayDownsample", "-1")
	assert params["frameRate"] == configurator.DefaultParams()["frameRate"]
	assert params["displayDownsample"] == configurator.DefaultParams()["displayDownsample"]


def test_camera_names_follow_numCams_override(tmp_path, monkeypatch):
	params = Params(tmp_path, monkeypatch, {"numCams": 1}, "--numCams", "3")
	assert params["numCams"] == 3
	assert params["cameraNames"] == ["Camera0", "Camera1", "Camera2"]
	assert params["cameraSelection"] == [0, 1, 2]


# Config values

def test_one_camera_name_alone_is_the_whole_name(tmp_path, monkeypatch):
	params = Params(tmp_path, monkeypatch, "numCams: 1\ncameraNames: Top\n")
	assert CamParams(params, 0, monkeypatch)["cameraName"] == "Top"


def test_one_camera_selection_alone_opens_that_camera(tmp_path, monkeypatch):
	params = Params(tmp_path, monkeypatch, "numCams: 1\ncameraSelection: 2\n")
	cam_params = CamParams(params, 0, monkeypatch)
	assert cam_params["device"] == "dev2"
	assert cam_params["cameraSerialNo"] == "sn2"


@pytest.mark.parametrize("key, value", [("cameraNames", "Top"), ("cameraSelection", "1")])
def test_one_value_for_several_cameras_is_refused(tmp_path, monkeypatch, key, value):
	# Before: every camera opened device 1, or the cameras were named "T" and "o"
	with pytest.raises(ValueError, match=key):
		Params(tmp_path, monkeypatch, "numCams: 2\n{}: {}\n".format(key, value))


def test_camera_lists_are_unchanged(tmp_path, monkeypatch):
	config = {"numCams": 2, "cameraNames": ["Top", "Side"], "cameraSelection": [1, 0]}
	params = Params(tmp_path, monkeypatch, config)
	first, second = CamParams(params, 0, monkeypatch), CamParams(params, 1, monkeypatch)
	assert (first["cameraName"], first["device"]) == ("Top", "dev1")
	assert (second["cameraName"], second["device"]) == ("Side", "dev0")


def test_display_frame_rate_zero_turns_the_preview_off(tmp_path, monkeypatch):
	params = Params(tmp_path, monkeypatch, {"numCams": 1, "displayFrameRate": 0})
	assert params["displayFrameRate"] == 0
	assert unicam.GrabData(dict(params, cameraName="Camera0"))["frameRatio"] == float("inf")


def test_gain_zero_is_zero_db(tmp_path, monkeypatch):
	assert Params(tmp_path, monkeypatch, {"numCams": 1, "cameraGain": 0})["cameraGain"] == 0
	assert Params(tmp_path, monkeypatch, {"numCams": 1, "cameraGain": -3})["cameraGain"] == 1


def test_per_camera_lists_on_range_checked_keys(tmp_path, monkeypatch):
	config = {"numCams": 2, "cameraExposureTimeInUs": [1000, 2000], "quality": [23, 0]}
	params = Params(tmp_path, monkeypatch, config)
	assert params["cameraExposureTimeInUs"] == [1000, 2000]
	assert params["quality"] == [23, configurator.DefaultParams()["quality"]]
	assert CamParams(params, 1, monkeypatch)["cameraExposureTimeInUs"] == 2000


def test_ffmpeg_path_none_leaves_imageio_alone(tmp_path, monkeypatch):
	Params(tmp_path, monkeypatch, "numCams: 1\nffmpegPath: None\n")
	assert "IMAGEIO_FFMPEG_EXE" not in os.environ
	Params(tmp_path, monkeypatch, "numCams: 1\nffmpegPath: /opt/ffmpeg/bin/ffmpeg\n")
	assert os.environ["IMAGEIO_FFMPEG_EXE"] == "/opt/ffmpeg/bin/ffmpeg"


def test_configurator_compiles_without_warnings():
	# `is not "None"` compared identity: a SyntaxWarning on Python 3.8+
	with open(os.path.join(ROOT, "campy", "configurator.py"), "rb") as f:
		source = f.read()
	with warnings.catch_warnings():
		warnings.simplefilter("error")
		compile(source, "configurator.py", "exec")


# Packaging

def test_setup_lists_what_campy_imports():
	with open(os.path.join(ROOT, "setup.py")) as f:
		call = next(node for node in ast.walk(ast.parse(f.read())) if isinstance(node, ast.Call)
			and getattr(node.func, "id", "") == "setup")
	args = {kw.arg: kw.value for kw in call.keywords}
	assert "imageio-ffmpeg" in ast.literal_eval(args["install_requires"]) # writer.py imports imageio_ffmpeg
	assert "python_requires" in args
