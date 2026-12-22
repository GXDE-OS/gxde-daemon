#!/usr/bin/python3
# Unit and integration tests for the gxde-wallpaper-slideshow plugin.
#
# All tests use temporary directories and fake policy sources / fake D-Bus
# callers / fake switchers; they never touch the real user configuration,
# dconf/gsettings database or desktop services.
#
# Run from anywhere:
#   python3 -m unittest -v plugins/wallpaper-slideshow/test_wallpaper_slideshow.py
# or:
#   cd plugins/wallpaper-slideshow && python3 test_wallpaper_slideshow.py

import base64
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import logging
import os
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
SCRIPT_PATH = os.path.join(SCRIPT_DIR, "gxde-wallpaper-slideshow")

# Tiny valid 32x32 PNG/JPEG/GIF fixtures so image tests never need external
# tools.  Video tests use ffmpeg when available, or an injected content-type
# function when ffmpeg is absent.
TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAIAAAD8GO2jAAAACXBIWXMAAAABAAAAAQBPJcTW"
    "AAAAKUlEQVR4nO3NsQ0AAAzCMP6/uUOfgM1S5jiXTNveAQAAAAAAAAAAQLEHYnzwLj35"
    "vHUAAAAASUVORK5CYII=")
TINY_JPG = base64.b64decode(
    "/9j/4AAQSkZJRgABAgAAAQABAAD//gAQTGF2YzYxLjE5LjEwMQD/2wBDAAgEBAQEBAUF"
    "BQUFBQYGBgYGBgYGBgYGBgYHBwcICAgHBwcGBgcHCAgICAkJCQgICAgJCQoKCgwMCwsO"
    "Dg4RERT/xABNAAEBAAAAAAAAAAAAAAAAAAAABgEBAQEAAAAAAAAAAAAAAAAAAAYHEAEAAAAA"
    "AAAAAAAAAAAAAAAAEQEAAAAAAAAAAAAAAAAAAAAA/8AAEQgAIAAgAwEiAAIRAAMRAP/aAAwD"
    "AQACEQMRAD8AiwEo38AAAAAB/9k=")
TINY_GIF = base64.b64decode(
    "R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==")


def load_plugin_module():
    name = "gxde_wallpaper_slideshow_under_test"
    loader = importlib.machinery.SourceFileLoader(name, SCRIPT_PATH)
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    loader.exec_module(module)
    return module


WPS = load_plugin_module()
LOG_NAME = WPS.APP_NAME


def require_ffmpeg():
    if shutil.which("ffmpeg") is None:
        raise unittest.SkipTest("ffmpeg is required for this test")
    return shutil.which("ffmpeg")


def make_video(path, extra=None):
    """Create a tiny real video with ffmpeg; returns path."""
    ffmpeg = require_ffmpeg()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if path.endswith(".mkv"):
        cmd = [ffmpeg, "-v", "error", "-y", "-f", "lavfi",
               "-i", "color=blue:s=32x32:d=0.2", "-pix_fmt", "yuv420p", path]
    elif path.endswith(".wmv"):
        cmd = [ffmpeg, "-v", "error", "-y", "-f", "lavfi",
               "-i", "color=blue:s=32x32:d=0.2", "-pix_fmt", "yuv420p",
               "-c:v", "wmv2", path]
    else:
        cmd = [ffmpeg, "-v", "error", "-y", "-f", "lavfi",
               "-i", "color=blue:s=32x32:d=0.2", "-pix_fmt", "yuv420p", path]
    if extra:
        cmd = cmd[:-1] + list(extra) + [cmd[-1]]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL)
    return path


def write_bytes(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(data)
    return path


def read_bytes(path):
    with open(path, "rb") as handle:
        return handle.read()


def write_text(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    return path


def write_json(path, data):
    return write_text(path, json.dumps(data) + "\n")


def read_json(path):
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


class FakeVariant:
    """Minimal GVariant stand-in with the unpack() API used by the plugin."""

    def __init__(self, value):
        self._value = value

    def unpack(self):
        return self._value


class Call:
    def __init__(self, service, path, interface, method, signature, values,
                 timeout_ms):
        self.service = service
        self.path = path
        self.interface = interface
        self.method = method
        self.signature = signature
        self.values = values
        self.timeout_ms = timeout_ms

    def __repr__(self):
        return "Call(%s, %s, %r)" % (self.service, self.method, self.values)


class FakeDBusCaller:
    """Synchronous fake for GioDBusCaller used by switcher tests."""

    def __init__(self, default=(True, None, FakeVariant((True,)))):
        self.calls = []
        self.responses = {}
        self.default = default
        self.cancelled = False

    def queue(self, service, method, *responses):
        self.responses.setdefault((service, method), []).extend(responses)

    def call(self, service, path, interface, method, signature, values,
             timeout_ms, callback):
        self.calls.append(Call(service, path, interface, method, signature,
                               values, timeout_ms))
        queue = self.responses.get((service, method))
        if queue:
            response = queue.pop(0)
        else:
            response = self.default
        if callable(response):
            response = response(service, method, values)
        ok, error, reply = response
        callback(ok, error, reply)

    def cancel_pending(self):
        self.cancelled = True

    def methods(self):
        return [call.method for call in self.calls]


class FakeSettings:
    def __init__(self, uris=None, set_result=True):
        self.uris = list(uris or [])
        self.set_result = set_result
        self.get_calls = []
        self.set_calls = []

    def get_strv(self, key):
        self.get_calls.append(key)
        return list(self.uris)

    def set_strv(self, key, value):
        self.set_calls.append((key, list(value)))
        if not self.set_result:
            return False
        self.uris = list(value)
        return True


class FakePolicySource:
    def __init__(self, raw=""):
        self.raw = raw
        self.callbacks = []
        self.disconnected = []

    def get_policy(self):
        return self.raw

    def connect_changed(self, callback):
        self.callbacks.append(callback)
        return len(self.callbacks)

    def disconnect_changed(self, handler_id):
        self.disconnected.append(handler_id)

    def emit(self, raw):
        self.raw = raw
        for callback in list(self.callbacks):
            callback(raw)


class FakeSwitcher:
    """Switcher fake.

    auto='success'/'fail': complete synchronously with success/failure.
    auto=None: store callbacks so tests can complete them manually.
    """

    def __init__(self, auto="success", switch_results=None):
        self.switches = []
        self.pending = []
        self.cancel_count = 0
        self.auto = auto
        self.switch_results = list(switch_results or [])

    def _result(self, results):
        if results:
            return results.pop(0)
        if self.auto == "success":
            return True, "fake-success"
        if self.auto == "fail":
            return False, "fake-failure"
        return None

    def switch(self, media, callback):
        self.switches.append(media)
        if self.switch_results:
            callback(*self.switch_results.pop(0))
            return
        if self.auto is None:
            self.pending.append((media, callback))
            return
        callback(*self._result([]))

    def cancel_pending(self):
        self.cancel_count += 1


class FakeLockSyncer:
    """Fake lock-screen syncer mirroring gxde-lock image/video persistence.

    Images are copied to the override image and recorded there; videos are not
    copied and are recorded by their source path in lock-wallpaper-media.json.
    """

    def __init__(self, override_path=None, results=None,
                 copy_to_override=True, kind_fn=None):
        self.override_path = override_path
        self.results = list(results or [])
        self.copy_to_override = copy_to_override
        self.kind_fn = kind_fn or self._infer_kind
        self.calls = []
        self.cancel_count = 0

    @staticmethod
    def _infer_kind(path):
        ext = os.path.splitext(path)[1].lower().lstrip(".")
        if ext in WPS.VIDEO_EXTENSIONS:
            return WPS.MEDIA_KIND_VIDEO
        return WPS.MEDIA_KIND_IMAGE

    def _record(self, path, kind):
        metadata_path = WPS.lock_media_metadata_path(self.override_path)
        write_json(metadata_path, {
            "version": 1,
            "path": path,
            "kind": kind,
        })

    def sync(self, media_path, callback, kind=None):
        self.calls.append(media_path)
        if self.results:
            ok, detail = self.results.pop(0)
        else:
            ok, detail = True, "top.gxde.Lock"
        if ok and self.override_path and self.copy_to_override:
            try:
                kind = self.kind_fn(media_path)
                if kind == WPS.MEDIA_KIND_VIDEO:
                    self._record(media_path, WPS.MEDIA_KIND_VIDEO)
                else:
                    os.makedirs(os.path.dirname(self.override_path),
                                exist_ok=True)
                    shutil.copyfile(media_path, self.override_path)
                    self._record(self.override_path, WPS.MEDIA_KIND_IMAGE)
            except OSError:
                pass
        callback(ok, detail)

    def cancel_pending(self):
        self.cancel_count += 1


class FakeLoginWatcher:
    def __init__(self, subscribed=True):
        self.subscribed = subscribed
        self.ensure_calls = 0
        self.closed = False
        self.on_resume = None

    def ensure_subscribed(self):
        self.ensure_calls += 1
        return self.subscribed

    def close(self):
        self.closed = True


class FakeBus:
    def __init__(self):
        self.subscribe_args = None
        self.callback = None
        self.unsubscribed = []
        self.closed = False

    def signal_subscribe(self, service, interface, member, path, arg0,
                         flags, callback, user_data):
        self.subscribe_args = (service, interface, member, path, arg0, flags)
        self.callback = callback
        return 42

    def signal_unsubscribe(self, subscription_id):
        self.unsubscribed.append(subscription_id)


class FakeAppearanceSettings:
    """Fake Gio.Settings for com.deepin.dde.appearance background-uris."""

    def __init__(self, uris=None):
        self.uris = list(uris or [])
        self.handlers = {}
        self._next_handler = 1

    def get_strv(self, key):
        assert key == "background-uris"
        return list(self.uris)

    def connect(self, signal_name, callback):
        handler_id = self._next_handler
        self._next_handler += 1
        self.handlers[handler_id] = (signal_name, callback)
        return handler_id

    def disconnect(self, handler_id):
        self.handlers.pop(handler_id, None)

    def emit_uris(self, uris):
        self.uris = list(uris)
        for handler_id, (signal_name, callback) in list(
                self.handlers.items()):
            if signal_name == "changed::background-uris":
                callback(self, "background-uris")


# ---------------------------------------------------------------------------
# GLib helpers for runtime tests
# ---------------------------------------------------------------------------

def pump_until(predicate, timeout=3.0, interval=0.01):
    GLib = WPS._ensure_gi()[1]
    context = GLib.MainContext.default()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        while context.pending():
            context.iteration(False)
        if predicate():
            return True
        time.sleep(interval)
    while context.pending():
        context.iteration(False)
    return predicate()


def pump_for(seconds):
    GLib = WPS._ensure_gi()[1]
    context = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while context.pending():
            context.iteration(False)
        time.sleep(0.01)


# ---------------------------------------------------------------------------
# Base test case
# ---------------------------------------------------------------------------

class BaseCase(unittest.TestCase):
    def setUp(self):
        self._logger = logging.getLogger(LOG_NAME)
        self._saved_level = self._logger.level
        self._saved_handlers = list(self._logger.handlers)
        self._saved_propagate = self._logger.propagate
        self._logger.setLevel(logging.CRITICAL)
        self.tmpdir = tempfile.TemporaryDirectory(prefix="wps-test-")
        self.addCleanup(self.tmpdir.cleanup)
        self.addCleanup(self._restore_logger)

    def _restore_logger(self):
        self._logger.handlers[:] = self._saved_handlers
        self._logger.setLevel(self._saved_level)
        self._logger.propagate = self._saved_propagate

    @property
    def tmp(self):
        return self.tmpdir.name

    def path(self, *parts):
        return os.path.join(self.tmp, *parts)

    def make_pic(self, relative, data=None):
        return write_bytes(self.path(relative),
                           TINY_PNG if data is None else data)

    def write_settings(self, config_dir, source, order="sequential",
                       lock_follow=None):
        os.makedirs(config_dir, exist_ok=True)
        payload = {"version": 1, "source": source, "order": order}
        if lock_follow is not None:
            payload["lockFollow"] = lock_follow
        return write_json(os.path.join(config_dir, "slideshow.json"), payload)

    def write_categories(self, config_dir, categories):
        os.makedirs(config_dir, exist_ok=True)
        return write_json(os.path.join(config_dir, "categories.json"),
                          {"version": 1, "categories": categories})

    def write_folders(self, config_dir, folders):
        os.makedirs(config_dir, exist_ok=True)
        return write_json(os.path.join(config_dir, "folders.json"),
                          {"version": 1, "folders": folders})

    def write_state(self, config_dir, state):
        os.makedirs(config_dir, exist_ok=True)
        return write_json(os.path.join(config_dir, "slideshow-state.json"),
                          state)

    def write_manual_source_marker(self, original_path, kind,
                                   marker_path=None, updated=None):
        marker_path = marker_path or self.path(
            "dde-file-manager", "lastWallpaperSource.json")
        os.makedirs(os.path.dirname(marker_path), exist_ok=True)
        write_json(marker_path, {
            "version": 1,
            "path": original_path,
            "kind": kind,
            "updated": (int(time.time() * 1000) if updated is None
                        else updated),
        })
        return marker_path


# ---------------------------------------------------------------------------
# Pure configuration parsing
# ---------------------------------------------------------------------------

class ConfigParsingTests(BaseCase):
    def test_parse_source(self):
        self.assertEqual(WPS.parse_source("all"), "all")
        self.assertEqual(WPS.parse_source(" system "), "system")
        self.assertEqual(WPS.parse_source("custom"), "custom")
        self.assertEqual(WPS.parse_source("category:My Cat"), "category:My Cat")
        self.assertEqual(WPS.parse_source("category: spaced "),
                         "category:spaced")
        self.assertEqual(WPS.parse_source("dir:/tmp/a/../b"),
                         "dir:/tmp/b")
        self.assertEqual(WPS.parse_source("dir:/tmp/with space"),
                         "dir:/tmp/with space")
        for invalid in ["", "   ", "bogus", "category:", "category:   ",
                        "dir:", "dir:relative/path", "system:foo",
                        "category", "dir", None, 42, ["all"]]:
            self.assertIsNone(WPS.parse_source(invalid), repr(invalid))

    def test_parse_order(self):
        for valid in ["random", "sequential", "reverse", " reverse "]:
            self.assertEqual(WPS.parse_order(valid), valid.strip())
        for invalid in ["", "shuffle", "RANDOM", None, 1]:
            self.assertIsNone(WPS.parse_order(invalid), repr(invalid))

    def test_normalize_settings_valid_and_defaults(self):
        settings, warnings = WPS.normalize_settings(
            {"version": 1, "source": "system", "order": "reverse"})
        self.assertEqual(settings, WPS.SlideshowSettings("system", "reverse"))
        self.assertEqual(warnings, [])

        settings, warnings = WPS.normalize_settings({})
        self.assertEqual(settings, WPS.SlideshowSettings("all", "random"))
        self.assertEqual(warnings, [])

        # Missing version is accepted (lenient restore of hand-written data).
        settings, warnings = WPS.normalize_settings(
            {"source": "custom", "order": "sequential"})
        self.assertEqual(settings, WPS.SlideshowSettings("custom",
                                                         "sequential"))
        self.assertEqual(warnings, [])

    def test_normalize_settings_fallbacks(self):
        settings, warnings = WPS.normalize_settings(
            {"version": 1, "source": "bogus", "order": "reverse"})
        self.assertEqual(settings,
                         WPS.SlideshowSettings("all", "reverse"))
        self.assertEqual(len(warnings), 1)

        settings, warnings = WPS.normalize_settings(
            {"version": 1, "source": "system", "order": "shuffle"})
        self.assertEqual(settings,
                         WPS.SlideshowSettings("system", "random"))
        self.assertEqual(len(warnings), 1)

        settings, warnings = WPS.normalize_settings(
            {"version": 1, "source": "dir:relative", "order": "bogus"})
        self.assertEqual(settings, WPS.SlideshowSettings("all", "random"))
        self.assertEqual(len(warnings), 2)

        for version in [2, 0, "1", True, None, [1]]:
            settings, warnings = WPS.normalize_settings(
                {"version": version, "source": "system",
                 "order": "reverse"})
            self.assertEqual(settings,
                             WPS.SlideshowSettings("all", "random"),
                             repr(version))
            self.assertTrue(warnings)

    def test_normalize_settings_non_object(self):
        for raw in [[], "all", 1, None]:
            settings, warnings = WPS.normalize_settings(raw)
            self.assertEqual(settings, WPS.SlideshowSettings("all", "random"))
            self.assertTrue(warnings)

    def test_load_slideshow_settings_missing_and_invalid(self):
        config = self.path("config")
        with self.assertLogs(LOG_NAME, level="INFO") as logs:
            settings = WPS.load_slideshow_settings(config)
        self.assertEqual(settings, WPS.SlideshowSettings("all", "random"))
        self.assertTrue(any("not found" in line for line in logs.output))

        write_text(os.path.join(config, "slideshow.json"), "{not json")
        with self.assertLogs(LOG_NAME, level="WARNING") as logs:
            settings = WPS.load_slideshow_settings(config)
        self.assertEqual(settings, WPS.SlideshowSettings("all", "random"))
        self.assertTrue(any("Failed to read" in line for line in logs.output))

        write_json(os.path.join(config, "slideshow.json"), [1, 2])
        with self.assertLogs(LOG_NAME, level="WARNING"):
            settings = WPS.load_slideshow_settings(config)
        self.assertEqual(settings, WPS.SlideshowSettings("all", "random"))

    def test_load_slideshow_settings_valid(self):
        config = self.path("config")
        write_json(os.path.join(config, "slideshow.json"),
                   {"version": 1, "source": "category:cat",
                    "order": "reverse"})
        settings = WPS.load_slideshow_settings(config)
        self.assertEqual(settings,
                         WPS.SlideshowSettings("category:cat", "reverse"))

    def test_load_slideshow_settings_lock_follow(self):
        config = self.path("config")
        write_json(os.path.join(config, "slideshow.json"),
                   {"version": 1, "source": "all", "order": "random",
                    "lockFollow": True})
        settings = WPS.load_slideshow_settings(config)
        self.assertTrue(settings.lock_follow)

        # Missing defaults to false; invalid types fall back to false with a
        # warning while source/order remain valid.
        for raw in ({"version": 1, "source": "custom", "order": "reverse"},
                    {"version": 1, "source": "custom", "order": "reverse",
                     "lockFollow": "yes"},
                    {"version": 1, "source": "custom", "order": "reverse",
                     "lockFollow": 1}):
            write_json(os.path.join(config, "slideshow.json"), raw)
            if "lockFollow" in raw:
                with self.assertLogs(LOG_NAME, level="WARNING"):
                    settings = WPS.load_slideshow_settings(config)
            else:
                settings = WPS.load_slideshow_settings(config)
            self.assertFalse(settings.lock_follow)
            self.assertEqual(settings.source, "custom")
            self.assertEqual(settings.order, "reverse")

    def test_categories_parsing(self):
        config = self.path("config")
        self.assertEqual(WPS.load_categories(config), [])

        self.write_categories(config, [
            {"name": "  Landscape  ", "paths": ["/a.jpg", "/a.jpg", " ",
                                               "/b.png", 5]},
            {"name": "Landscape", "paths": ["/dup.jpg"]},
            {"name": "", "paths": ["/empty.jpg"]},
            {"name": "Empty"},
            "not-an-object",
            {"name": "Dir", "paths": "/not-a-list"},
        ])
        categories = WPS.load_categories(config)
        self.assertEqual([c.name for c in categories],
                         ["Landscape", "Empty", "Dir"])
        self.assertEqual(categories[0].paths, ("/a.jpg", "/b.png"))
        self.assertEqual(categories[1].paths, ())
        self.assertEqual(categories[2].paths, ())

        write_text(os.path.join(config, "categories.json"), "garbage")
        with self.assertLogs(LOG_NAME, level="WARNING"):
            self.assertEqual(WPS.load_categories(config), [])

        write_json(os.path.join(config, "categories.json"), {"categories": 1})
        with self.assertLogs(LOG_NAME, level="WARNING"):
            self.assertEqual(WPS.load_categories(config), [])

    def test_folders_parsing(self):
        config = self.path("config")
        self.assertEqual(WPS.load_folders(config), [])

        self.write_folders(config, [
            "/abs/one/", "/abs/one", "relative/path", "", 7,
            "/abs/two/../three",
        ])
        self.assertEqual(WPS.load_folders(config),
                         ["/abs/one", "/abs/three"])

        write_text(os.path.join(config, "folders.json"), "{oops")
        with self.assertLogs(LOG_NAME, level="WARNING"):
            self.assertEqual(WPS.load_folders(config), [])

        write_json(os.path.join(config, "folders.json"), {"folders": "x"})
        with self.assertLogs(LOG_NAME, level="WARNING"):
            self.assertEqual(WPS.load_folders(config), [])

    def test_parse_policy(self):
        cases = {
            "": ("off", 0),
            "   ": ("off", 0),
            "login": ("login", 0),
            " login ": ("login", 0),
            "wakeup": ("wakeup", 0),
            "1": ("seconds", 1),
            " 30 ": ("seconds", 30),
            "3600": ("seconds", 3600),
            str(WPS.MAX_INTERVAL_SECONDS): ("seconds",
                                            WPS.MAX_INTERVAL_SECONDS),
            "0": ("invalid", 0),
            "-5": ("invalid", 0),
            "30.5": ("invalid", 0),
            "abc": ("invalid", 0),
            "LOGIN": ("invalid", 0),
            str(WPS.MAX_INTERVAL_SECONDS + 1): ("invalid", 0),
        }
        for raw, expected in cases.items():
            policy = WPS.parse_policy(raw)
            self.assertEqual((policy.kind, policy.seconds), expected,
                             repr(raw))
        self.assertEqual(WPS.parse_policy(None).kind, "off")

    def test_parse_source_state_normalization(self):
        # dir paths are normalized so state/config comparisons are stable.
        a = WPS.parse_source("dir:/tmp/x/../y/")
        b = WPS.parse_source("dir:/tmp/y")
        self.assertEqual(a, b)


# ---------------------------------------------------------------------------
# Pool resolution
# ---------------------------------------------------------------------------

class MediaFixtureCase(BaseCase):
    def setUp(self):
        super().setUp()
        self.config = self.path("config")
        self.sys_deepin = self.path("system", "deepin")
        self.sys_gxde = self.path("system", "gxde")
        self.custom = self.path("custom")
        self.pics = self.path("pics")
        self.folder = self.path("folder")
        os.makedirs(self.config, exist_ok=True)
        os.makedirs(self.sys_deepin, exist_ok=True)
        os.makedirs(self.sys_gxde, exist_ok=True)
        os.makedirs(self.custom, exist_ok=True)
        os.makedirs(self.folder, exist_ok=True)
        self.sys_dirs = [self.sys_deepin, self.sys_gxde]

    def resolve(self, source, order="sequential", content_type_fn=None,
                categories=None, folders=None):
        settings = WPS.SlideshowSettings(source=source, order=order)
        return WPS.resolve_pool(
            settings,
            self.config,
            system_dirs=self.sys_dirs,
            custom_dir=self.custom,
            categories=categories,
            folders=folders,
            content_type_fn=content_type_fn,
        )

    def rel(self, media):
        return [(os.path.relpath(item.path, self.tmp), item.kind)
                for item in media]


class PoolResolutionTests(MediaFixtureCase):
    def test_system_source_recursive_sorted_and_validated(self):
        a = self.make_pic("system/deepin/a.png")
        b = self.make_pic("system/deepin/nested/b.JPG", TINY_JPG)
        c = write_bytes(self.path("system/gxde/c.gif"), TINY_GIF)
        write_bytes(self.path("system/gxde/fake.png"), b"not an image\n")
        write_text(self.path("system/deepin/readme.txt"), "ignore me")
        write_bytes(self.path("system/deepin/noext"), TINY_PNG)
        write_bytes(self.path("system/deepin/empty.mp4"), b"")
        self.make_pic("custom/not-in-system.png")
        self.make_pic("pics/not-in-system.png")

        pool = self.resolve("system")
        expected = sorted(os.path.realpath(p) for p in [a, b, c])
        self.assertEqual([item.path for item in pool], expected)
        self.assertEqual([item.kind for item in pool],
                         ["image", "image", "image"])

    def test_custom_source_recursive_images_and_videos(self):
        a = self.make_pic("custom/one.png")
        nested = self.make_pic("custom/sub/two.png")
        self.make_pic("system/deepin/sys.png")
        self.make_pic("folder/folder.png")
        video = write_bytes(self.path("custom/video.mp4"), b"dummy-video")
        stub = lambda p: ("video/mp4" if p.endswith(".mp4")
                          else WPS.default_content_type(p))
        pool = self.resolve("custom", content_type_fn=stub)
        expected = sorted(os.path.realpath(p) for p in [a, nested, video])
        self.assertEqual([item.path for item in pool], expected)
        kinds = {item.path: item.kind for item in pool}
        self.assertEqual(kinds[os.path.realpath(video)], "video")
        self.assertEqual(kinds[os.path.realpath(a)], "image")

    def test_all_source_union_dedupe_and_mixed_media(self):
        sys_pic = self.make_pic("system/deepin/a.png")
        self.make_pic("system/gxde/b.png")
        custom_pic = self.make_pic("custom/c.png")
        cat_pic = self.make_pic("pics/cat.png")
        folder_pic = self.make_pic("folder/f.png")
        nested_pic = self.make_pic("folder/nested/n.png")
        self.make_pic("pics/unlisted.png")
        # Same file can be referenced by category, folder and symlink.
        os.makedirs(self.path("pics"), exist_ok=True)
        link_in_folder = os.path.join(self.folder, "link-a.png")
        os.symlink(sys_pic, link_in_folder)
        self.write_categories(self.config, [
            {"name": "cat1", "paths": [cat_pic]},
        ])
        self.write_folders(self.config, [self.folder])
        video = write_bytes(self.path("custom/v.mp4"), b"dummy")
        stub = lambda p: ("video/mp4" if p.endswith(".mp4")
                          else WPS.default_content_type(p))

        pool = self.resolve("all", content_type_fn=stub)
        paths = [item.path for item in pool]
        expected = sorted(os.path.realpath(p) for p in [
            sys_pic, self.path("system/gxde/b.png"), custom_pic,
            cat_pic, folder_pic, nested_pic, video,
        ])
        self.assertEqual(paths, expected)
        self.assertEqual(paths, sorted(set(paths)))
        kinds = {item.path: item.kind for item in pool}
        self.assertEqual(kinds[os.path.realpath(video)], "video")
        self.assertEqual(kinds[os.path.realpath(folder_pic)], "image")
        self.assertNotIn(os.path.realpath(self.path("pics/unlisted.png")),
                         paths)

    def test_all_source_includes_unlisted_pics_dir_via_category(self):
        # cat1 has the pics directory as a path: recursive scanning includes
        # both cat.png and unlisted.png.
        listed = self.make_pic("pics/listed.png")
        unlisted = self.make_pic("pics/unlisted.png")
        self.write_categories(self.config, [
            {"name": "cat1", "paths": [self.path("pics")]},
        ])
        pool = self.resolve("all")
        self.assertEqual([item.path for item in pool],
                         sorted(os.path.realpath(p) for p in [listed,
                                                              unlisted]))

    def test_category_source_files_and_dirs_and_missing_paths(self):
        file_a = self.make_pic("pics/a.png")
        dir_b = self.make_pic("pics/sub/b.png")
        dir_c = self.make_pic("pics/sub/c.png")
        self.make_pic("pics/other.png")
        self.write_categories(self.config, [
            {"name": "cat1",
             "paths": [file_a, self.path("pics", "sub"),
                       self.path("missing.png")]},
        ])
        with self.assertLogs(LOG_NAME, level="WARNING") as logs:
            pool = self.resolve("category:cat1")
        expected = sorted(os.path.realpath(p) for p in [file_a, dir_b, dir_c])
        self.assertEqual([item.path for item in pool], expected)
        self.assertTrue(any("path not found" in line for line in logs.output))

        # Spaced category names are trimmed consistently.
        self.assertEqual(self.resolve("category: cat1 "), pool)

    def test_category_missing_or_empty(self):
        self.write_categories(self.config, [
            {"name": "empty", "paths": []},
        ])
        with self.assertLogs(LOG_NAME, level="WARNING") as logs:
            self.assertEqual(self.resolve("category:nope"), [])
        self.assertTrue(any("not found" in line for line in logs.output))
        with self.assertLogs(LOG_NAME, level="WARNING") as logs:
            self.assertEqual(self.resolve("category:empty"), [])
        self.assertTrue(any("no paths" in line for line in logs.output))

        write_text(os.path.join(self.config, "categories.json"), "bad")
        with self.assertLogs(LOG_NAME, level="WARNING"):
            self.assertEqual(self.resolve("category:cat1"), [])

    def test_dir_source_recursive_and_errors(self):
        a = self.make_pic("folder/a.png")
        b = self.make_pic("folder/nested/b.png")
        write_bytes(self.path("folder/fake.png"), b"text")
        write_bytes(self.path("folder/fake.mp4"), b"text")
        write_text(self.path("folder/notes.txt"), "text")
        os.symlink(a, os.path.join(self.folder, "link.png"))
        pool = self.resolve("dir:" + self.folder)
        self.assertEqual([item.path for item in pool],
                         sorted([os.path.realpath(a), os.path.realpath(b)]))

        with self.assertLogs(LOG_NAME, level="WARNING"):
            self.assertEqual(self.resolve("dir:" + self.path("no-such-dir")),
                             [])
        with self.assertLogs(LOG_NAME, level="WARNING"):
            self.assertEqual(self.resolve("dir:" + a), [])
        with self.assertLogs(LOG_NAME, level="WARNING"):
            self.assertEqual(self.resolve("dir:relative"), [])

    def test_missing_and_empty_pools_warn_without_crash(self):
        with self.assertLogs(LOG_NAME, level="WARNING") as logs:
            self.assertEqual(self.resolve("system"), [])
        self.assertTrue(any("empty" in line for line in logs.output))

        empty_custom = self.path("empty-custom")
        os.makedirs(empty_custom, exist_ok=True)
        settings = WPS.SlideshowSettings(source="custom", order="random")
        with self.assertLogs(LOG_NAME, level="WARNING") as logs:
            pool = WPS.resolve_pool(
                settings, self.config, system_dirs=self.sys_dirs,
                custom_dir=empty_custom)
        self.assertEqual(pool, [])
        self.assertTrue(any("empty" in line for line in logs.output))

        # all with a missing custom dir still works when system dirs exist.
        self.make_pic("system/deepin/a.png")
        pool = WPS.resolve_pool(
            WPS.SlideshowSettings("all", "random"), self.config,
            system_dirs=self.sys_dirs,
            custom_dir=self.path("does-not-exist"))
        self.assertEqual(len(pool), 1)

    def test_invalid_source_and_injected_data(self):
        with self.assertLogs(LOG_NAME, level="WARNING"):
            self.assertEqual(self.resolve("bogus"), [])

        pics = [self.make_pic("pics/a.png"), self.make_pic("pics/b.png")]
        categories = [WPS.Category("injected", tuple(pics))]
        pool = self.resolve("category:injected", categories=categories,
                            folders=[])
        self.assertEqual([item.path for item in pool],
                         sorted(os.path.realpath(p) for p in pics))

    def test_fake_extension_rejected_by_real_gio_and_stub(self):
        fake_png = write_text(self.path("pics/fake.png"), "not an image\n")
        fake_mp4 = write_text(self.path("pics/fake.mp4"), "not a video\n")
        real_png = self.make_pic("pics/real.png")
        pool = self.resolve("dir:" + self.pics)
        self.assertEqual([item.path for item in pool],
                         [os.path.realpath(real_png)])
        self.assertEqual(WPS.default_content_type(fake_png), "")
        self.assertEqual(WPS.default_content_type(fake_mp4), "")

        # With an injected content-type function both files are accepted,
        # proving pool code classifies by media kind from the inspector.
        stub = lambda p: ("video/mp4" if p.endswith(".mp4") else "image/png")
        pool = self.resolve("dir:" + self.pics, content_type_fn=stub)
        kinds = {os.path.basename(item.path): item.kind for item in pool}
        self.assertEqual(kinds, {"fake.png": "image", "fake.mp4": "video",
                                 "real.png": "image"})

    def test_inspect_wallpaper_file(self):
        png = self.make_pic("pics/a.png")
        stub_png = lambda p: "image/png"
        stub_video = lambda p: "video/mp4"
        stub_text = lambda p: "text/plain"
        self.assertEqual(
            WPS.inspect_wallpaper_file(png, stub_png),
            WPS.MediaFile(os.path.realpath(png), "image", "image/png"))
        self.assertEqual(
            WPS.inspect_wallpaper_file(png, stub_video).kind, "video")
        self.assertIsNone(WPS.inspect_wallpaper_file(png, stub_text))
        self.assertIsNone(WPS.inspect_wallpaper_file(
            self.path("pics/missing.png"), stub_png))
        self.assertIsNone(WPS.inspect_wallpaper_file(
            write_text(self.path("pics/a.txt"), "x"), stub_png))

    def test_unreadable_fifo_and_corrupt_files_are_filtered_not_deleted(self):
        real = self.make_pic("pics/real.png")
        fake = write_text(self.path("pics/corrupt.png"), "not an image\n")
        unreadable = self.make_pic("pics/unreadable.png")
        os.chmod(unreadable, 0)
        self.addCleanup(lambda: os.chmod(unreadable, 0o644))
        fifo = self.path("pics/fifo.png")
        os.mkfifo(fifo)
        self.assertTrue(os.access(unreadable, os.R_OK) is False
                        or os.geteuid() == 0)
        pool = self.resolve("dir:" + self.pics)
        expected = [os.path.realpath(real)]
        if not os.access(unreadable, os.R_OK):
            self.assertNotIn(os.path.realpath(unreadable),
                             [item.path for item in pool])
        self.assertNotIn(os.path.realpath(fake),
                         [item.path for item in pool])
        self.assertNotIn(os.path.realpath(fifo),
                         [item.path for item in pool])
        self.assertEqual([item.path for item in pool], expected)
        # Resolution never deletes or rewrites user files.
        self.assertTrue(os.path.isfile(fake))
        self.assertTrue(os.path.exists(unreadable))
        self.assertTrue(os.path.exists(fifo))
        self.assertTrue(os.path.isfile(real))

    def test_real_gio_video_formats(self):
        require_ffmpeg()
        mp4 = make_video(self.path("vid/a.mp4"))
        mkv = make_video(self.path("vid/a.mkv"))
        wmv = make_video(self.path("vid/a.wmv"))
        fake = write_text(self.path("vid/fake.mp4"), "not video\n")
        self.assertEqual(WPS.default_content_type(mp4), "video/mp4")
        self.assertEqual(WPS.default_content_type(mkv), "video/x-matroska")
        self.assertEqual(WPS.default_content_type(wmv), "video/x-ms-wmv")
        self.assertEqual(WPS.default_content_type(fake), "")
        pool = self.resolve("dir:" + self.path("vid"))
        self.assertEqual([item.path for item in pool],
                         sorted(os.path.realpath(p) for p in [mp4, mkv, wmv]))
        self.assertTrue(all(item.kind == "video" for item in pool))

    def test_symlink_canonical_dedupe(self):
        target = self.make_pic("system/deepin/target.png")
        os.makedirs(self.path("folder"), exist_ok=True)
        os.symlink(target, os.path.join(self.folder, "alias.png"))
        self.make_pic("folder/second.png")
        self.write_folders(self.config, [self.folder])
        pool = self.resolve("all")
        self.assertEqual([item.path for item in pool],
                         sorted([os.path.realpath(target),
                                 os.path.realpath(
                                     self.path("folder/second.png"))]))


# ---------------------------------------------------------------------------
# All-invalid fallback helpers
# ---------------------------------------------------------------------------

class FallbackHelperTests(BaseCase):
    def make_media_fixture(self):
        default1 = self.make_pic("defaults/default_background.png")
        default2 = self.make_pic("defaults/desktop.png")
        corrupt_default = write_text(self.path("defaults/broken.jpg"),
                                     "not an image\n")
        b1 = self.make_pic("builtin1/z.png")
        b2 = self.make_pic("builtin1/m.png")
        b3 = self.make_pic("builtin2/a.png")
        write_text(self.path("builtin1/broken.jpg"), "not an image\n")
        write_text(self.path("builtin1/readme.txt"), "ignore")
        video = write_text(self.path("builtin1/clip.mp4"), "dummy-video")
        return {
            "defaults": [default1, default2],
            "corrupt_default": corrupt_default,
            "builtins": [b1, b2, b3],
            "dirs": [self.path("builtin1"), self.path("builtin2")],
            "video": video,
        }

    def test_collect_defaults_then_sorted_builtins_images_only(self):
        fx = self.make_media_fixture()
        checker = lambda p: ("video/mp4" if p.endswith(".mp4")
                             else WPS.default_content_type(p))
        candidates = WPS.collect_fallback_candidates(
            default_paths=[fx["corrupt_default"], fx["defaults"][0],
                           fx["defaults"][1]],
            builtin_dirs=fx["dirs"],
            content_type_fn=checker,
        )
        expected_builtins = sorted(
            os.path.realpath(path) for path in fx["builtins"])
        self.assertEqual(
            [item.path for item in candidates],
            [os.path.realpath(fx["defaults"][0]),
             os.path.realpath(fx["defaults"][1])] + expected_builtins)
        self.assertTrue(all(item.kind == "image" for item in candidates))
        self.assertNotIn(os.path.realpath(fx["video"]),
                         [item.path for item in candidates])
        self.assertNotIn(os.path.realpath(fx["corrupt_default"]),
                         [item.path for item in candidates])

    def test_collect_excludes_already_failed_paths_and_dedupes(self):
        fx = self.make_media_fixture()
        # The first default is also inside the built-in dirs (like
        # /usr/share/backgrounds/default_background.jpg).
        os.makedirs(self.path("builtin1"), exist_ok=True)
        dup = write_bytes(os.path.join(self.path("builtin1"), "dup.png"),
                          TINY_PNG)
        candidates = WPS.collect_fallback_candidates(
            default_paths=[fx["defaults"][0]],
            builtin_dirs=fx["dirs"],
            exclude_paths=[os.path.realpath(fx["builtins"][0])],
        )
        paths = [item.path for item in candidates]
        self.assertNotIn(os.path.realpath(fx["builtins"][0]), paths)
        self.assertEqual(len(paths), len(set(paths)))
        self.assertIn(os.path.realpath(dup), paths)

        # If every default is excluded, built-ins are still usable.
        candidates = WPS.collect_fallback_candidates(
            default_paths=[fx["defaults"][0], fx["defaults"][1]],
            builtin_dirs=fx["dirs"],
            exclude_paths=[os.path.realpath(fx["defaults"][0]),
                           os.path.realpath(fx["defaults"][1])],
        )
        self.assertTrue(all(item.path.startswith(os.path.realpath(
            self.path("builtin"))) for item in candidates))
        self.assertEqual(
            [item.path for item in candidates],
            sorted(os.path.realpath(p)
                   for p in fx["builtins"] + [dup]))

    def test_xdg_builtin_dirs_and_env_overrides(self):
        data_home = self.path("data-home")
        data_dir = self.path("data-dir")
        env = {
            "XDG_DATA_HOME": data_home,
            "XDG_DATA_DIRS": data_dir + os.pathsep + "/usr/share",
        }
        with unittest.mock.patch.dict(os.environ, env, clear=False):
            dirs = WPS.default_builtin_wallpaper_dirs()
        self.assertIn(os.path.join(data_home, "wallpapers"), dirs)
        self.assertIn(os.path.join(data_home, "backgrounds"), dirs)
        self.assertIn(os.path.join(data_dir, "wallpapers"), dirs)
        self.assertIn(os.path.join(data_dir, "backgrounds"), dirs)
        for fixed in WPS.BUILTIN_WALLPAPER_DIRS:
            self.assertIn(fixed, dirs)
        self.assertEqual(len(dirs), len(set(dirs)))

        custom_dirs = self.path("custom-builtin-a") + os.pathsep \
            + self.path("custom-builtin-b")
        custom_defaults = self.path("d1.png") + os.pathsep \
            + self.path("d2.png")
        with unittest.mock.patch.dict(os.environ, {
                "GXDE_WALLPAPER_SLIDESHOW_BUILTIN_DIRS": custom_dirs,
                "GXDE_WALLPAPER_SLIDESHOW_DEFAULT_WALLPAPERS": custom_defaults,
                "GXDE_WALLPAPER_SLIDESHOW_CACHE_DIR": self.path("cache-x"),
        }, clear=False):
            self.assertEqual(WPS.default_builtin_wallpaper_dirs(),
                             (self.path("custom-builtin-a"),
                              self.path("custom-builtin-b")))
            self.assertEqual(WPS.default_fallback_paths(),
                             (self.path("d1.png"), self.path("d2.png")))
            self.assertEqual(WPS.black_png_path(),
                             os.path.join(self.path("cache-x"),
                                          "fallback-black.png"))

    def test_black_png_generation_cache_and_regeneration(self):
        cache = self.path("cache")
        path = WPS.black_png_path(cache)
        self.assertEqual(path, os.path.join(cache, "fallback-black.png"))
        generated = WPS.ensure_black_png(cache)
        self.assertEqual(generated, path)
        self.assertTrue(os.path.isfile(path))
        with open(path, "rb") as handle:
            data = handle.read()
        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(WPS.default_content_type(path), "image/png")
        # Verify the PNG is a 1x1 pure black RGB image.
        width, height, depth, color_type = struct.unpack(">IIBB", data[16:26])
        self.assertEqual((width, height, depth, color_type), (1, 1, 8, 2))
        # A corrupt cached file is regenerated atomically.
        write_text(path, "corrupt")
        regenerated = WPS.ensure_black_png(cache)
        self.assertEqual(regenerated, path)
        self.assertEqual(WPS.default_content_type(path), "image/png")
        with open(path, "rb") as handle:
            self.assertNotEqual(handle.read(), b"corrupt")
        # File lives in the cache directory only, never in custom-wallpapers.
        self.assertEqual(os.listdir(cache), ["fallback-black.png"])


# ---------------------------------------------------------------------------
# Reserved directory filtering (parity with chooser isReservedWallpaperDir)
# ---------------------------------------------------------------------------

class ReservedDirectoryTests(BaseCase):
    def setUp(self):
        super().setUp()
        self.home = self.path("home")
        self.home_config = os.path.join(self.home, ".config")
        self.xdg_config = self.path("xdg-config")
        self.xdg_data = self.path("xdg-data")
        for directory in (self.home, self.home_config, self.xdg_config,
                          self.xdg_data):
            os.makedirs(directory, exist_ok=True)
        patcher = unittest.mock.patch.dict(os.environ, {
            "HOME": self.home,
            "XDG_CONFIG_HOME": self.xdg_config,
            "XDG_DATA_HOME": self.xdg_data,
            "XDG_CACHE_HOME": self.path("xdg-cache"),
        }, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.config = self.path("config")
        self.pics = self.path("pics")
        self.custom = self.path("custom-lib")
        for directory in (self.config, self.pics, self.custom):
            os.makedirs(directory, exist_ok=True)

    def test_is_reserved_wallpaper_dir_matches_chooser_rules(self):
        home_library = os.path.join(
            self.home_config, "deepin", "dde-daemon", "appearance",
            "custom-wallpapers")
        reserved = [
            "/",
            self.home,
            self.home_config,
            self.xdg_config,
            self.xdg_data,
            "/usr/share/wallpapers",
            "/usr/share/wallpapers/deepin",
            "/usr/share",
            "/usr/local/share",
            "/usr/local/share/wallpapers",
            "/usr/share/backgrounds",
            "/usr/local/share/backgrounds",
            os.path.join(self.xdg_data, "wallpapers"),
            os.path.join(self.xdg_data, "backgrounds"),
            home_library,
            self.custom,
            self.tmp,  # ancestor of HOME/custom library
        ]
        for path in reserved:
            self.assertTrue(
                WPS.is_reserved_wallpaper_dir(path, custom_dir=self.custom),
                "expected reserved: %r" % path)

        allowed = [
            self.pics,
            os.path.join(self.pics, "nested"),
            os.path.join(self.home, "Pictures"),
            os.path.join(self.home, "Pictures", "nested"),
            os.path.join(self.home_config, "my-wallpapers"),
            os.path.join(self.xdg_config, "my-wallpapers"),
            os.path.join(self.xdg_data, "my-wallpapers"),
            self.path("other"),
        ]
        for path in allowed:
            self.assertFalse(
                WPS.is_reserved_wallpaper_dir(path, custom_dir=self.custom),
                "expected allowed: %r" % path)

        link_home = os.path.join(self.pics, "link-home")
        os.symlink(self.home, link_home)
        self.assertTrue(WPS.is_reserved_wallpaper_dir(
            link_home, custom_dir=self.custom))
        link_normal = os.path.join(self.pics, "link-normal")
        os.symlink(self.path("other"), link_normal)
        self.assertFalse(WPS.is_reserved_wallpaper_dir(
            link_normal, custom_dir=self.custom))

        # Tilde paths are expanded consistently.
        self.assertTrue(WPS.is_reserved_wallpaper_dir("~", self.custom))
        self.assertTrue(WPS.is_reserved_wallpaper_dir(
            "~/.config", self.custom))
        self.assertFalse(WPS.is_reserved_wallpaper_dir(
            "~/Pictures", self.custom))

    def test_all_skips_reserved_folders_and_category_dirs_without_traversal(self):
        sys_dir = self.path("sys")
        os.makedirs(sys_dir, exist_ok=True)
        sys_pic = self.make_pic("sys/sys.png")
        custom_pic = self.make_pic("custom-lib/lib.png")
        home_pic = self.make_pic("home/hidden.png")
        normal_pic = self.make_pic("pics/normal.png")
        cat_dir = self.path("catdir")
        cat_pic = self.make_pic("catdir/cat.png")
        xdg_wallpapers = os.path.join(self.xdg_data, "wallpapers")
        os.makedirs(xdg_wallpapers, exist_ok=True)
        explicit_reserved_file = self.make_pic(
            os.path.join(xdg_wallpapers, "explicit.png"))

        self.write_folders(self.config, [
            "/",
            self.home,
            self.home_config,
            self.xdg_config,
            "/usr/share/wallpapers",
            xdg_wallpapers,
            explicit_reserved_file,
            self.custom,
            self.pics,
        ])
        self.write_categories(self.config, [
            {"name": "cat1", "paths": [
                self.home,
                self.xdg_config,
                xdg_wallpapers,
                cat_dir,
                explicit_reserved_file,
            ]},
        ])

        walked = []
        original_walk = WPS._walk_wallpaper_dir

        def recording_walk(root):
            walked.append(os.path.realpath(root))
            return original_walk(root)

        with unittest.mock.patch.object(
                WPS, "_walk_wallpaper_dir", side_effect=recording_walk):
            with self.assertLogs(LOG_NAME, level="WARNING") as logs:
                pool = WPS.resolve_pool(
                    WPS.SlideshowSettings("all", "sequential"),
                    self.config, system_dirs=[sys_dir],
                    custom_dir=self.custom)

        expected = sorted(os.path.realpath(path) for path in [
            sys_pic, custom_pic, normal_pic, cat_pic,
            explicit_reserved_file])
        self.assertEqual([item.path for item in pool], expected)
        # Reserved directories were never traversed; explicit single file inside
        # a reserved root was still included as a file.
        for forbidden in ["/", self.home, self.home_config, self.xdg_config,
                          "/usr/share/wallpapers", xdg_wallpapers]:
            self.assertNotIn(os.path.realpath(forbidden), walked)
        self.assertIn(os.path.realpath(sys_dir), walked)
        self.assertIn(os.path.realpath(self.custom), walked)
        self.assertIn(os.path.realpath(self.pics), walked)
        self.assertIn(os.path.realpath(cat_dir), walked)
        self.assertNotIn(os.path.realpath(home_pic),
                         [item.path for item in pool])
        self.assertTrue(any("reserved" in line for line in logs.output))
        # User files untouched.
        for path in (home_pic, explicit_reserved_file, sys_pic, normal_pic):
            self.assertTrue(os.path.isfile(path))

    def test_category_source_skips_reserved_dirs_but_keeps_explicit_file(self):
        xdg_wallpapers = os.path.join(self.xdg_data, "wallpapers")
        os.makedirs(xdg_wallpapers, exist_ok=True)
        explicit_file = self.make_pic(
            os.path.join(xdg_wallpapers, "explicit.png"))
        self.write_categories(self.config, [
            {"name": "cat1", "paths": [self.home, self.xdg_config,
                                       explicit_file]},
        ])
        walked = []
        original_walk = WPS._walk_wallpaper_dir

        def recording_walk(root):
            walked.append(os.path.realpath(root))
            return original_walk(root)

        with unittest.mock.patch.object(
                WPS, "_walk_wallpaper_dir", side_effect=recording_walk):
            with self.assertLogs(LOG_NAME, level="WARNING") as logs:
                pool = WPS.resolve_pool(
                    WPS.SlideshowSettings("category:cat1", "sequential"),
                    self.config, system_dirs=[],
                    custom_dir=self.custom)
        self.assertEqual([item.path for item in pool],
                         [os.path.realpath(explicit_file)])
        self.assertEqual(walked, [])
        self.assertTrue(any("reserved" in line for line in logs.output))

    def test_dir_source_reserved_skipped_normal_allowed(self):
        normal_pic = self.make_pic("pics/normal.png")
        self.make_pic("home/hidden.png")
        walked = []
        original_walk = WPS._walk_wallpaper_dir

        def recording_walk(root):
            walked.append(os.path.realpath(root))
            return original_walk(root)

        with unittest.mock.patch.object(
                WPS, "_walk_wallpaper_dir", side_effect=recording_walk):
            for reserved_dir in (self.home, self.home_config,
                                 self.xdg_config, self.xdg_data,
                                 "/usr/share/wallpapers", "/"):
                with self.assertLogs(LOG_NAME, level="WARNING") as logs:
                    pool = WPS.resolve_pool(
                        WPS.SlideshowSettings("dir:" + reserved_dir,
                                              "sequential"),
                        self.config, system_dirs=[],
                        custom_dir=self.custom)
                self.assertEqual(pool, [], reserved_dir)
                self.assertTrue(any("reserved" in line
                                    for line in logs.output), reserved_dir)
            self.assertEqual(walked, [])
            pool = WPS.resolve_pool(
                WPS.SlideshowSettings("dir:" + self.pics, "sequential"),
                self.config, system_dirs=[], custom_dir=self.custom)
        self.assertEqual([item.path for item in pool],
                         [os.path.realpath(normal_pic)])
        self.assertEqual(walked, [os.path.realpath(self.pics)])

    def test_system_and_custom_sources_still_scan_explicit_roots(self):
        sys_dir = self.path("sys")
        os.makedirs(sys_dir, exist_ok=True)
        sys_pic = self.make_pic("sys/sys.png")
        custom_default = os.path.join(
            self.xdg_config, "deepin", "dde-daemon", "appearance",
            "custom-wallpapers")
        custom_pic = self.make_pic(
            "xdg-config/deepin/dde-daemon/appearance/custom-wallpapers/c.png")
        pool = WPS.resolve_pool(
            WPS.SlideshowSettings("system", "sequential"), self.config,
            system_dirs=[sys_dir], custom_dir=custom_default)
        self.assertEqual([item.path for item in pool],
                         [os.path.realpath(sys_pic)])
        pool = WPS.resolve_pool(
            WPS.SlideshowSettings("custom", "sequential"), self.config,
            system_dirs=[sys_dir], custom_dir=custom_default)
        self.assertEqual([item.path for item in pool],
                         [os.path.realpath(custom_pic)])
        pool = WPS.resolve_pool(
            WPS.SlideshowSettings("all", "sequential"), self.config,
            system_dirs=[sys_dir], custom_dir=custom_default)
        self.assertEqual([item.path for item in pool],
                         sorted([os.path.realpath(sys_pic),
                                 os.path.realpath(custom_pic)]))


class DynamicWallpaperPathTests(BaseCase):
    def test_default_paths_home_writer_and_xdg_compat(self):
        home = self.path("home")
        xdg = self.path("xdg")
        home_path = os.path.join(home, ".config", "GXDE", "dde-file-manager",
                                 "dynamicWallpaper")
        xdg_path = os.path.join(xdg, "GXDE", "dde-file-manager",
                                "dynamicWallpaper")
        with unittest.mock.patch.dict(os.environ, {
                "HOME": home, "XDG_CONFIG_HOME": xdg}, clear=False):
            self.assertEqual(WPS.default_dynamic_wallpaper_paths(),
                             (home_path, xdg_path))
            self.assertEqual(WPS.default_dynamic_wallpaper_path(),
                             home_path)
        with unittest.mock.patch.dict(os.environ, {
                "HOME": home,
                "XDG_CONFIG_HOME": os.path.join(home, ".config")},
                clear=False):
            self.assertEqual(WPS.default_dynamic_wallpaper_paths(),
                             (home_path,))
        override = self.path("override", "dynamicWallpaper")
        with unittest.mock.patch.dict(os.environ, {
                "HOME": home, "XDG_CONFIG_HOME": xdg,
                "GXDE_WALLPAPER_SLIDESHOW_DYNAMIC_WALLPAPER_FILE": override,
        }, clear=False):
            self.assertEqual(WPS.default_dynamic_wallpaper_paths(),
                             (override,))
            self.assertEqual(WPS.default_dynamic_wallpaper_path(), override)


# ---------------------------------------------------------------------------
# Ordering and state selection
# ---------------------------------------------------------------------------

class OrderingTests(BaseCase):
    POOL = ["/wp/a.png", "/wp/b.png", "/wp/c.png"]

    def test_sequential(self):
        state = WPS.SlideshowState(source="all", order="sequential")
        self.assertEqual(WPS.select_next(self.POOL, "sequential", state,
                                         now=100), "/wp/a.png")
        self.assertEqual(state.last_file, "/wp/a.png")
        self.assertEqual(state.last_change, 100)
        self.assertEqual(state.showed, ["/wp/a.png"])
        self.assertEqual(WPS.select_next(self.POOL, "sequential", state,
                                         now=101), "/wp/b.png")
        self.assertEqual(WPS.select_next(self.POOL, "sequential", state,
                                         now=102), "/wp/c.png")
        self.assertEqual(WPS.select_next(self.POOL, "sequential", state,
                                         now=103), "/wp/a.png")
        self.assertEqual(state.showed, ["/wp/a.png", "/wp/b.png", "/wp/c.png"])

    def test_sequential_last_file_not_in_pool_starts_first(self):
        state = WPS.SlideshowState(source="all", order="sequential",
                                   last_file="/wp/zzz.png",
                                   showed=["/wp/zzz.png"])
        self.assertEqual(WPS.select_next(self.POOL, "sequential", state,
                                         now=5), "/wp/a.png")

    def test_sequential_last_file_middle_and_unsorted_input(self):
        state = WPS.SlideshowState(source="all", order="sequential",
                                   last_file="/wp/b.png")
        pool = ["/wp/c.png", "/wp/a.png", "/wp/b.png", "/wp/a.png"]
        self.assertEqual(WPS.select_next(pool, "sequential", state, now=1),
                         "/wp/c.png")

    def test_reverse(self):
        state = WPS.SlideshowState(source="all", order="reverse")
        self.assertEqual(WPS.select_next(self.POOL, "reverse", state,
                                         now=100), "/wp/c.png")
        self.assertEqual(WPS.select_next(self.POOL, "reverse", state,
                                         now=101), "/wp/b.png")
        self.assertEqual(WPS.select_next(self.POOL, "reverse", state,
                                         now=102), "/wp/a.png")
        self.assertEqual(WPS.select_next(self.POOL, "reverse", state,
                                         now=103), "/wp/c.png")
        self.assertEqual(state.last_file, "/wp/c.png")

    def test_reverse_invalid_last_file_starts_last(self):
        state = WPS.SlideshowState(source="all", order="reverse",
                                   last_file="/wp/zzz.png")
        self.assertEqual(WPS.select_next(self.POOL, "reverse", state,
                                         now=1), "/wp/c.png")

    def test_empty_pool_does_not_touch_state(self):
        state = WPS.SlideshowState(source="all", order="random",
                                   last_change=7, last_file="/wp/a.png",
                                   showed=["/wp/a.png"])
        self.assertIsNone(WPS.select_next([], "sequential", state, now=99))
        self.assertEqual(state.last_change, 7)
        self.assertEqual(state.last_file, "/wp/a.png")
        self.assertEqual(state.showed, ["/wp/a.png"])

    def test_random_no_repeat_within_round_and_reset(self):
        pool = ["/wp/%02d.png" % i for i in range(5)]
        state = WPS.SlideshowState(source="all", order="random")
        rng = random.Random(1234)
        picks = [WPS.select_next(pool, "random", state, rng=rng, now=i)
                 for i in range(25)]
        for round_index in range(5):
            block = picks[round_index * 5:(round_index + 1) * 5]
            self.assertEqual(sorted(block), sorted(pool),
                             "round %d not a permutation: %r"
                             % (round_index, block))
        for previous, current in zip(picks, picks[1:]):
            self.assertNotEqual(previous, current)
        self.assertEqual(len(state.showed), 5)

    def test_random_avoids_immediate_repeat_on_reset(self):
        class FirstChoice:
            def __init__(self):
                self.calls = []

            def choice(self, sequence):
                self.calls.append(list(sequence))
                return sequence[0]

        state = WPS.SlideshowState(source="all", order="random")
        rng = FirstChoice()
        picks = [WPS.select_next(self.POOL, "random", state, rng=rng, now=i)
                 for i in range(4)]
        # Round 1: first pick has no last_file restriction -> a, then b, c.
        # Round 2: last_file=c, so c is excluded -> a.
        self.assertEqual(picks, ["/wp/a.png", "/wp/b.png", "/wp/c.png",
                                 "/wp/a.png"])
        self.assertEqual(state.showed, ["/wp/a.png"])
        self.assertEqual(rng.calls[3], ["/wp/a.png", "/wp/b.png"])

    def test_random_avoids_last_file_even_if_not_in_showed(self):
        state = WPS.SlideshowState(source="all", order="random",
                                   last_file="/wp/a.png", showed=[])
        rng = random.Random(3)
        previous = state.last_file
        for _ in range(10):
            selected = WPS.select_next(self.POOL, "random", state, rng=rng,
                                       now=1)
            self.assertNotEqual(selected, previous)
            previous = selected

    def test_random_allows_last_file_when_only_remaining_candidate(self):
        class FirstChoice:
            def choice(self, sequence):
                return sequence[0]

        state = WPS.SlideshowState(source="all", order="random",
                                   last_file="/wp/a.png",
                                   showed=["/wp/b.png", "/wp/c.png"])
        selected = WPS.select_next(self.POOL, "random", state,
                                   rng=FirstChoice(), now=1)
        self.assertEqual(selected, "/wp/a.png")
        # The partial round was not reset because a candidate remained.
        self.assertEqual(state.showed,
                         ["/wp/b.png", "/wp/c.png", "/wp/a.png"])

    def test_random_single_item_pool(self):
        state = WPS.SlideshowState(source="all", order="random")
        for i in range(3):
            self.assertEqual(
                WPS.select_next(["/wp/only.png"], "random", state,
                                rng=random.Random(i), now=i),
                "/wp/only.png")
        self.assertEqual(state.showed, ["/wp/only.png"])

    def test_sequential_single_item_pool(self):
        state = WPS.SlideshowState(source="all", order="sequential")
        self.assertEqual(
            WPS.select_next(["/wp/only.png"], "sequential", state, now=1),
            "/wp/only.png")
        self.assertEqual(
            WPS.select_next(["/wp/only.png"], "sequential", state, now=2),
            "/wp/only.png")


# ---------------------------------------------------------------------------
# State persistence and engine
# ---------------------------------------------------------------------------

class StateAndEngineTests(BaseCase):
    def setUp(self):
        super().setUp()
        self.config = self.path("config")
        self.pics = self.path("pics")
        os.makedirs(self.config, exist_ok=True)
        os.makedirs(self.pics, exist_ok=True)
        self.a = self.make_pic("pics/a.png")
        self.b = self.make_pic("pics/b.png")
        self.c = self.make_pic("pics/c.png")
        self.custom = self.path("custom")
        os.makedirs(self.custom, exist_ok=True)

    def make_engine(self, rng_seed=1, content_type_fn=None):
        return WPS.SlideshowEngine(
            self.config,
            system_dirs=[],
            custom_dir=self.custom,
            content_type_fn=content_type_fn,
            rng=random.Random(rng_seed),
        )

    def test_state_roundtrip_atomic(self):
        state = WPS.SlideshowState(
            source="dir:/x", order="reverse", last_change=123456,
            last_file="/wp/a.png", showed=["/wp/a.png", "/wp/b.png"])
        self.assertTrue(WPS.save_state(self.config, state))
        path = os.path.join(self.config, "slideshow-state.json")
        raw = read_json(path)
        self.assertEqual(raw, {
            "version": 1,
            "source": "dir:/x",
            "order": "reverse",
            "last_change": 123456,
            "last_file": "/wp/a.png",
            "showed": ["/wp/a.png", "/wp/b.png"],
        })
        self.assertFalse(any(name.startswith(".slideshow-state.json")
                             for name in os.listdir(self.config)))
        loaded, reset = WPS.load_state(
            self.config, WPS.SlideshowSettings("dir:/x", "reverse"))
        self.assertFalse(reset)
        self.assertEqual(loaded, state)

    def test_state_mismatch_resets_only_showed_and_last_file(self):
        self.write_state(self.config, {
            "version": 1, "source": "system", "order": "random",
            "last_change": 999, "last_file": "/old/a.png",
            "showed": ["/old/a.png", "/old/b.png"],
        })
        state, reset = WPS.load_state(
            self.config, WPS.SlideshowSettings("all", "random"))
        self.assertTrue(reset)
        self.assertEqual(state.source, "all")
        self.assertEqual(state.order, "random")
        self.assertEqual(state.last_file, "")
        self.assertEqual(state.showed, [])
        self.assertEqual(state.last_change, 999)

        # Order mismatch also resets.
        self.write_state(self.config, {
            "version": 1, "source": "all", "order": "random",
            "last_change": 5, "last_file": "/x", "showed": ["/x"],
        })
        state, reset = WPS.load_state(
            self.config, WPS.SlideshowSettings("all", "sequential"))
        self.assertTrue(reset)
        self.assertEqual(state.last_file, "")
        self.assertEqual(state.showed, [])

    def test_state_missing_and_malformed(self):
        state, reset = WPS.load_state(
            self.config, WPS.SlideshowSettings("all", "random"))
        self.assertFalse(reset)
        self.assertEqual(state, WPS.SlideshowState("all", "random"))

        write_text(os.path.join(self.config, "slideshow-state.json"), "{bad")
        state, reset = WPS.load_state(
            self.config, WPS.SlideshowSettings("system", "reverse"))
        self.assertTrue(reset)
        self.assertEqual(state.source, "system")
        self.assertEqual(state.order, "reverse")
        self.assertEqual(state.last_file, "")
        self.assertEqual(state.showed, [])

        for bad in [[], "string", {"version": 2, "source": "all",
                                   "order": "random"},
                    {"version": "1", "source": "all", "order": "random"}]:
            write_json(os.path.join(self.config, "slideshow-state.json"), bad)
            _, reset = WPS.load_state(
                self.config, WPS.SlideshowSettings("all", "random"))
            self.assertTrue(reset, repr(bad))

    def test_state_tolerates_missing_version_and_bad_fields(self):
        self.write_state(self.config, {
            "source": "all", "order": "random",
            "last_change": "not-a-number", "last_file": 42,
            "showed": ["/a", "/a", 7, None, "/b"],
        })
        with self.assertLogs(LOG_NAME, level="WARNING"):
            state, reset = WPS.load_state(
                self.config, WPS.SlideshowSettings("all", "random"))
        self.assertFalse(reset)
        self.assertEqual(state.last_change, 0)
        self.assertEqual(state.last_file, "")
        self.assertEqual(state.showed, ["/a", "/b"])

    def test_engine_sequential_persists_and_restores(self):
        self.write_settings(self.config, "dir:" + self.pics, "sequential")
        engine = self.make_engine()
        engine.start()
        media1 = engine.next_media(now=100)
        self.assertEqual(media1.path, os.path.realpath(self.a))
        self.assertEqual(media1.kind, "image")
        media2 = engine.next_media(now=101)
        self.assertEqual(media2.path, os.path.realpath(self.b))
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state["source"], "dir:" + self.pics)
        self.assertEqual(state["order"], "sequential")
        self.assertEqual(state["last_file"], os.path.realpath(self.b))
        self.assertEqual(state["showed"],
                         [os.path.realpath(self.a), os.path.realpath(self.b)])
        self.assertEqual(state["last_change"], 101)

        # Restart: resumes after last_file.
        engine2 = self.make_engine()
        engine2.start()
        media3 = engine2.next_media(now=102)
        self.assertEqual(media3.path, os.path.realpath(self.c))
        media4 = engine2.next_media(now=103)
        self.assertEqual(media4.path, os.path.realpath(self.a))

    def test_engine_reverse_restores(self):
        self.write_settings(self.config, "dir:" + self.pics, "reverse")
        engine = self.make_engine()
        engine.start()
        self.assertEqual(engine.next_media(now=1).path,
                         os.path.realpath(self.c))
        engine2 = self.make_engine()
        engine2.start()
        self.assertEqual(engine2.next_media(now=2).path,
                         os.path.realpath(self.b))

    def test_engine_random_restores_showed(self):
        self.write_settings(self.config, "dir:" + self.pics, "random")
        engine = self.make_engine(rng_seed=42)
        engine.start()
        first = engine.next_media(now=1)
        second = engine.next_media(now=2)
        self.assertNotEqual(first.path, second.path)
        seen = {first.path, second.path}
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(set(state["showed"]), seen)
        self.assertEqual(len(state["showed"]), 2)

        engine2 = self.make_engine(rng_seed=43)
        engine2.start()
        third = engine2.next_media(now=3)
        self.assertNotIn(third.path, seen)
        state2 = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(set(state2["showed"]), {os.path.realpath(x)
                                                 for x in [self.a, self.b,
                                                           self.c]})

    def test_engine_start_resets_mismatched_state_and_saves(self):
        self.write_settings(self.config, "dir:" + self.pics, "sequential")
        self.write_state(self.config, {
            "version": 1, "source": "system", "order": "random",
            "last_change": 77, "last_file": "/old.png",
            "showed": ["/old.png"],
        })
        engine = self.make_engine()
        engine.start()
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state["source"], "dir:" + self.pics)
        self.assertEqual(state["order"], "sequential")
        self.assertEqual(state["last_file"], "")
        self.assertEqual(state["showed"], [])
        self.assertEqual(state["last_change"], 77)

    def test_engine_start_repairs_malformed_state(self):
        self.write_settings(self.config, "dir:" + self.pics, "sequential")
        write_text(os.path.join(self.config, "slideshow-state.json"), "{bad")
        engine = self.make_engine()
        with self.assertLogs(LOG_NAME, level="WARNING"):
            engine.start()
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state["source"], "dir:" + self.pics)
        self.assertEqual(state["last_file"], "")

    def test_engine_reload_source_change_resets_state(self):
        self.write_settings(self.config, "dir:" + self.pics, "sequential")
        engine = self.make_engine()
        engine.start()
        self.assertEqual(engine.next_media(now=10).path,
                         os.path.realpath(self.a))
        self.write_settings(self.config, "dir:" + self.pics, "reverse")
        result = engine.reload()
        self.assertTrue(result.settings_changed)
        self.assertTrue(result.order_changed)
        self.assertFalse(result.source_changed)
        self.assertTrue(result.state_reset)
        self.assertEqual(result.previous_order, "sequential")
        self.assertEqual(result.settings.order, "reverse")
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state["order"], "reverse")
        self.assertEqual(state["last_file"], "")
        self.assertEqual(state["showed"], [])
        # Reverse selection starts from the last path after reset.
        self.assertEqual(engine.next_media(now=11).path,
                         os.path.realpath(self.c))

    def test_engine_reload_source_change(self):
        self.write_settings(self.config, "dir:" + self.pics, "sequential")
        engine = self.make_engine()
        engine.start()
        engine.next_media(now=10)
        other = self.path("other")
        self.make_pic("other/z.png")
        self.write_settings(self.config, "dir:" + other, "sequential")
        result = engine.reload()
        self.assertTrue(result.settings_changed)
        self.assertTrue(result.source_changed)
        self.assertTrue(result.state_reset)
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state["source"], "dir:" + other)
        self.assertEqual(state["last_file"], "")
        selected = engine.next_media(now=11)
        self.assertEqual(selected.path, os.path.realpath(
            os.path.join(other, "z.png")))

    def test_engine_reload_same_settings_keeps_state(self):
        self.write_settings(self.config, "dir:" + self.pics, "sequential")
        engine = self.make_engine()
        engine.start()
        engine.next_media(now=10)
        before = read_json(os.path.join(self.config, "slideshow-state.json"))
        # Touch an unrelated config file and rewrite identical settings.
        self.write_settings(self.config, "dir:" + self.pics, "sequential")
        self.write_categories(self.config, [])
        result = engine.reload()
        self.assertFalse(result.settings_changed)
        self.assertFalse(result.state_reset)
        after = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(before, after)
        self.assertEqual(engine.next_media(now=11).path,
                         os.path.realpath(self.b))

    def test_engine_reload_lock_follow_toggle_keeps_state(self):
        self.write_settings(self.config, "dir:" + self.pics, "sequential",
                            lock_follow=False)
        engine = self.make_engine()
        engine.start()
        engine.next_media(now=10)
        before = read_json(os.path.join(self.config, "slideshow-state.json"))

        self.write_settings(self.config, "dir:" + self.pics, "sequential",
                            lock_follow=True)
        result = engine.reload()
        self.assertTrue(result.settings_changed)
        self.assertTrue(result.lock_follow_changed)
        self.assertFalse(result.previous_lock_follow)
        self.assertTrue(result.settings.lock_follow)
        self.assertFalse(result.source_changed)
        self.assertFalse(result.order_changed)
        self.assertFalse(result.state_reset)
        self.assertEqual(
            read_json(os.path.join(self.config, "slideshow-state.json")),
            before)
        self.assertEqual(engine.next_media(now=11).path,
                         os.path.realpath(self.b))

        # Toggling follow off also leaves the playlist state/round intact.
        state_before = read_json(os.path.join(
            self.config, "slideshow-state.json"))
        self.write_settings(self.config, "dir:" + self.pics, "sequential",
                            lock_follow=False)
        result = engine.reload()
        self.assertTrue(result.lock_follow_changed)
        self.assertTrue(result.previous_lock_follow)
        self.assertFalse(result.settings.lock_follow)
        self.assertFalse(result.state_reset)
        self.assertEqual(
            read_json(os.path.join(self.config, "slideshow-state.json")),
            state_before)

    def test_engine_reload_defaults_when_file_removed(self):
        self.write_settings(self.config, "system", "reverse")
        engine = self.make_engine()
        engine.start()
        os.unlink(os.path.join(self.config, "slideshow.json"))
        result = engine.reload()
        self.assertTrue(result.settings_changed)
        self.assertEqual(result.settings,
                         WPS.SlideshowSettings("all", "random"))
        self.assertEqual(result.previous_source, "system")
        self.assertTrue(result.state_reset)

    def test_engine_picks_up_category_and_folder_changes(self):
        self.write_settings(self.config, "category:cat1", "sequential")
        self.write_categories(self.config, [
            {"name": "cat1", "paths": [self.a]},
        ])
        engine = self.make_engine()
        engine.start()
        self.assertEqual(engine.next_media(now=1).path,
                         os.path.realpath(self.a))
        self.write_categories(self.config, [
            {"name": "cat1", "paths": [self.a, self.b]},
        ])
        self.assertEqual(engine.next_media(now=2).path,
                         os.path.realpath(self.b))
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state["showed"],
                         [os.path.realpath(self.a), os.path.realpath(self.b)])

        # folders.json participates in "all".
        folder = self.path("folder")
        self.make_pic("folder/f.png")
        self.write_settings(self.config, "all", "sequential")
        self.write_folders(self.config, [folder])
        engine.reload()
        pool = engine.build_pool()
        self.assertIn(os.path.realpath(os.path.join(folder, "f.png")),
                      [item.path for item in pool])

    def test_engine_empty_pool_no_switch_no_state_change(self):
        empty = self.path("empty")
        os.makedirs(empty, exist_ok=True)
        self.write_settings(self.config, "dir:" + empty, "sequential")
        engine = self.make_engine()
        engine.start()
        with self.assertLogs(LOG_NAME, level="WARNING"):
            self.assertIsNone(engine.next_media(now=1))
        self.assertFalse(os.path.exists(
            os.path.join(self.config, "slideshow-state.json")))

        # Existing state is preserved while the pool is empty.
        self.write_state(self.config, {
            "version": 1, "source": "dir:" + empty, "order": "sequential",
            "last_change": 55, "last_file": "/kept.png",
            "showed": ["/kept.png"],
        })
        engine2 = self.make_engine()
        engine2.start()
        # The repeated empty-pool warning is rate limited (debug only), so no
        # WARNING is required on the second attempt.
        self.assertIsNone(engine2.next_media(now=2))
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state["last_file"], "/kept.png")
        self.assertEqual(state["showed"], ["/kept.png"])

    def test_empty_pool_warning_is_rate_limited(self):
        empty = self.path("empty")
        os.makedirs(empty, exist_ok=True)
        self.write_settings(self.config, "dir:" + empty, "sequential")
        engine = self.make_engine()
        engine.start()
        with self.assertLogs(LOG_NAME, level="INFO") as logs:
            self.assertIsNone(engine.next_media(now=1))
            self.assertIsNone(engine.next_media(now=2))
        empty_warnings = [line for line in logs.output
                          if "Wallpaper pool is empty" in line]
        self.assertEqual(len(empty_warnings), 1, logs.output)

    def test_engine_last_file_not_in_pool(self):
        self.write_settings(self.config, "dir:" + self.pics, "sequential")
        self.write_state(self.config, {
            "version": 1, "source": "dir:" + self.pics,
            "order": "sequential", "last_change": 1,
            "last_file": "/no/such/file.png", "showed": ["/no/such/file.png"],
        })
        engine = self.make_engine()
        engine.start()
        self.assertEqual(engine.next_media(now=2).path,
                         os.path.realpath(self.a))

    def test_engine_last_file_disappears_falls_back(self):
        self.write_settings(self.config, "dir:" + self.pics, "sequential")
        engine = self.make_engine()
        engine.start()
        self.assertEqual(engine.next_media(now=1).path,
                         os.path.realpath(self.a))
        os.unlink(self.a)
        selected = engine.next_media(now=2)
        self.assertEqual(selected.path, os.path.realpath(self.b))
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state["last_file"], os.path.realpath(self.b))
        self.assertNotIn(os.path.realpath(self.a),
                         [item.path for item in engine.build_pool()])
        self.assertTrue(os.path.exists(self.b))
        self.assertTrue(os.path.exists(self.c))

    def test_engine_dry_run_like_state_update(self):
        # Engine itself never switches; next_media only selects/persists.
        self.write_settings(self.config, "dir:" + self.pics, "sequential")
        engine = self.make_engine()
        engine.start()
        with self.assertLogs(LOG_NAME, level="INFO") as logs:
            media = engine.next_media(now=42)
        self.assertEqual(media.kind, "image")
        self.assertTrue(any("source=dir:" in line and "order=sequential" in line
                            and "type=image" in line for line in logs.output))


# ---------------------------------------------------------------------------
# D-Bus switcher (static images + videos)
# ---------------------------------------------------------------------------

class SwitcherTests(BaseCase):
    def setUp(self):
        super().setUp()
        self.image = self.make_pic("pics/photo.png")
        self.video = write_bytes(self.path("pics/movie.mp4"), b"video-data")
        self.content_fn = lambda p: (
            "video/mp4" if p.endswith(".mp4") else "image/png")
        self.caller = FakeDBusCaller()
        self.settings = FakeSettings()

    def make_switcher(self, **kwargs):
        kwargs.setdefault("caller", self.caller)
        kwargs.setdefault("appearance_settings", self.settings)
        kwargs.setdefault("content_type_fn", self.content_fn)
        return WPS.WallpaperSwitcher(**kwargs)

    def run_switch(self, media, **kwargs):
        results = []
        switcher = self.make_switcher(**kwargs)
        switcher.switch(media, lambda ok, detail: results.append((ok, detail)))
        self.assertEqual(len(results), 1)
        return results[0]

    def image_media(self, path=None):
        return WPS.MediaFile(os.path.realpath(path or self.image), "image",
                             "image/png")

    def video_media(self, path=None):
        return WPS.MediaFile(os.path.realpath(path or self.video), "video",
                             "video/mp4")

    # -- static image happy path ------------------------------------------

    def test_static_image_uses_transient_panel_only(self):
        ok, detail = self.run_switch(self.image_media())
        self.assertTrue(ok)
        self.assertEqual(detail, "desktop-panel-transient")
        self.assertEqual(self.caller.methods(),
                         ["SetDynamicWallpaperTransient",
                          "SetWallpaperTransient"])
        stop_call, set_call = self.caller.calls
        self.assertEqual(stop_call.signature, "(s)")
        self.assertEqual(stop_call.values, ("",))
        self.assertEqual(set_call.signature, "(s)")
        self.assertEqual(set_call.values, (os.path.realpath(self.image),))
        self.assertEqual(set_call.service, WPS.DESKTOP_SERVICE)
        self.assertEqual(self.settings.set_calls, [])
        self.assertNotIn("Set", self.caller.methods())
        self.assertNotIn("SetWallpaper", self.caller.methods())
        self.assertNotIn("SetDynamicWallpaper", self.caller.methods())

    def test_static_image_transient_stop_error_tries_legacy_stop(self):
        self.caller.queue(WPS.DESKTOP_SERVICE,
                          "SetDynamicWallpaperTransient",
                          (False, "UnknownMethod", None))
        with self.assertLogs(LOG_NAME, level="INFO") as logs:
            ok, detail = self.run_switch(self.image_media())
        self.assertTrue(ok)
        self.assertEqual(detail, "desktop-panel-transient")
        self.assertEqual(self.caller.methods(), [
            "SetDynamicWallpaperTransient", "SetDynamicWallpaper",
            "SetWallpaperTransient"])
        self.assertEqual(self.caller.calls[1].values, ("",))
        self.assertTrue(any("SetDynamicWallpaperTransient" in line
                            and "trying SetDynamicWallpaper" in line
                            for line in logs.output))

    def test_static_image_transient_stop_rejected_tries_legacy_stop(self):
        self.caller.queue(WPS.DESKTOP_SERVICE,
                          "SetDynamicWallpaperTransient",
                          (True, None, FakeVariant((False,))))
        ok, detail = self.run_switch(self.image_media())
        self.assertTrue(ok)
        self.assertEqual(detail, "desktop-panel-transient")
        self.assertEqual(self.caller.methods(), [
            "SetDynamicWallpaperTransient", "SetDynamicWallpaper",
            "SetWallpaperTransient"])

    def test_static_image_both_stops_fail_still_sets_wallpaper(self):
        self.caller.queue(WPS.DESKTOP_SERVICE,
                          "SetDynamicWallpaperTransient",
                          (False, "stop transient failed", None))
        self.caller.queue(WPS.DESKTOP_SERVICE, "SetDynamicWallpaper",
                          (False, "stop legacy failed", None))
        with self.assertLogs(LOG_NAME, level="INFO") as logs:
            ok, detail = self.run_switch(self.image_media())
        self.assertTrue(ok)
        self.assertEqual(detail, "desktop-panel-transient")
        self.assertEqual(self.caller.methods(), [
            "SetDynamicWallpaperTransient", "SetDynamicWallpaper",
            "SetWallpaperTransient"])
        self.assertTrue(any("stop legacy failed" in line
                            for line in logs.output))

    def test_static_image_legacy_stop_rejected_continues(self):
        self.caller.queue(WPS.DESKTOP_SERVICE,
                          "SetDynamicWallpaperTransient",
                          (False, "missing", None))
        self.caller.queue(WPS.DESKTOP_SERVICE, "SetDynamicWallpaper",
                          (True, None, FakeVariant((False,))))
        ok, detail = self.run_switch(self.image_media())
        self.assertTrue(ok)
        self.assertEqual(detail, "desktop-panel-transient")
        self.assertEqual(self.caller.methods(), [
            "SetDynamicWallpaperTransient", "SetDynamicWallpaper",
            "SetWallpaperTransient"])

    # -- SetWallpaperTransient failure -> Appearance.Set fallback ----------

    def test_static_image_transient_error_falls_back_to_appearance(self):
        self.caller.queue(
            WPS.DESKTOP_SERVICE, "SetWallpaperTransient",
            (False, "UnknownMethod: SetWallpaperTransient", None))
        with self.assertLogs(LOG_NAME, level="WARNING") as logs:
            ok, detail = self.run_switch(self.image_media())
        self.assertTrue(ok)
        self.assertEqual(detail, "appearance-fallback")
        self.assertEqual(self.caller.methods(),
                         ["SetDynamicWallpaperTransient",
                          "SetWallpaperTransient", "Set"])
        appearance = self.caller.calls[2]
        self.assertEqual(appearance.service, WPS.APPEARANCE_SERVICE)
        self.assertEqual(appearance.signature, "(ss)")
        self.assertEqual(appearance.values,
                         ("background", WPS.path_to_file_uri(
                             os.path.realpath(self.image))))
        self.assertNotIn("SetWallpaper", self.caller.methods())
        self.assertNotIn("SetDynamicWallpaper", self.caller.methods())
        self.assertEqual(self.settings.set_calls, [])
        self.assertTrue(any("SetWallpaperTransient failed" in line
                            and "no wallpaper library copy" in line
                            for line in logs.output))

    def test_static_image_transient_rejected_falls_back_to_appearance(self):
        self.caller.queue(WPS.DESKTOP_SERVICE, "SetWallpaperTransient",
                          (True, None, FakeVariant((False,))))
        ok, detail = self.run_switch(self.image_media())
        self.assertTrue(ok)
        self.assertEqual(detail, "appearance-fallback")
        self.assertEqual(self.caller.methods(),
                         ["SetDynamicWallpaperTransient",
                          "SetWallpaperTransient", "Set"])
        self.assertNotIn("SetWallpaper", self.caller.methods())

    def test_static_image_transient_and_appearance_fail_gsettings_fallback(self):
        self.settings = FakeSettings([
            "file:///old/0.png", "file:///old/1.png", "file:///old/2.png"])
        self.caller.queue(WPS.DESKTOP_SERVICE, "SetWallpaperTransient",
                          (False, "panel failed", None))
        self.caller.queue(WPS.APPEARANCE_SERVICE, "Set",
                          (False, "appearance failed", None))
        ok, detail = self.run_switch(self.image_media())
        self.assertTrue(ok)
        self.assertEqual(detail, "gsettings-fallback")
        uri = WPS.path_to_file_uri(os.path.realpath(self.image))
        self.assertEqual(self.settings.set_calls,
                         [("background-uris",
                           [uri, "file:///old/1.png", "file:///old/2.png"])])
        self.assertEqual(self.settings.uris,
                         [uri, "file:///old/1.png", "file:///old/2.png"])
        self.assertNotIn("SetWallpaper", self.caller.methods())

    def test_static_image_gsettings_fallback_empty_list(self):
        self.settings = FakeSettings([])
        self.caller.queue(WPS.DESKTOP_SERVICE, "SetWallpaperTransient",
                          (False, "panel failed", None))
        self.caller.queue(WPS.APPEARANCE_SERVICE, "Set",
                          (False, "appearance failed", None))
        ok, detail = self.run_switch(self.image_media())
        self.assertTrue(ok)
        self.assertEqual(detail, "gsettings-fallback")
        self.assertEqual(self.settings.uris,
                         [WPS.path_to_file_uri(os.path.realpath(self.image))])

    def test_static_image_all_fallbacks_fail(self):
        self.settings = FakeSettings(["file:///old.png"], set_result=False)
        self.caller.queue(WPS.DESKTOP_SERVICE, "SetWallpaperTransient",
                          (False, "panel boom", None))
        self.caller.queue(WPS.APPEARANCE_SERVICE, "Set",
                          (False, "appearance boom", None))
        with self.assertLogs(LOG_NAME, level="WARNING") as logs:
            ok, detail = self.run_switch(self.image_media())
        self.assertFalse(ok)
        self.assertIn("panel SetWallpaperTransient", detail)
        self.assertIn("panel boom", detail)
        self.assertIn("appearance boom", detail)
        self.assertIn("GSettings", detail)
        self.assertEqual(self.caller.methods(),
                         ["SetDynamicWallpaperTransient",
                          "SetWallpaperTransient", "Set"])
        self.assertNotIn("SetWallpaper", self.caller.methods())
        self.assertTrue(any("Failed to apply static wallpaper" in line
                            for line in logs.output))
        self.assertTrue(self.settings.set_calls)

    def test_static_image_missing_file(self):
        media = self.image_media()
        os.unlink(media.path)
        ok, detail = self.run_switch(media)
        self.assertFalse(ok)
        self.assertIn("no longer exists", detail)
        self.assertEqual(self.caller.calls, [])

    def test_switcher_dry_run_makes_no_calls(self):
        ok, detail = self.run_switch(self.image_media(), dry_run=True)
        self.assertTrue(ok)
        self.assertEqual(detail, "dry-run")
        self.assertEqual(self.caller.calls, [])

    # -- videos ------------------------------------------------------------

    def test_video_uses_transient_set_dynamic_wallpaper(self):
        ok, detail = self.run_switch(self.video_media())
        self.assertTrue(ok)
        self.assertEqual(detail, "desktop-panel-transient")
        self.assertEqual(self.caller.methods(),
                         ["SetDynamicWallpaperTransient"])
        call = self.caller.calls[0]
        self.assertEqual(call.values, (os.path.realpath(self.video),))
        self.assertEqual(call.signature, "(s)")
        self.assertEqual(self.caller.calls[0].service, WPS.DESKTOP_SERVICE)

    def test_video_transient_error_falls_back_to_legacy_panel(self):
        self.caller.queue(WPS.DESKTOP_SERVICE,
                          "SetDynamicWallpaperTransient",
                          (False, "UnknownMethod", None))
        with self.assertLogs(LOG_NAME, level="WARNING") as logs:
            ok, detail = self.run_switch(self.video_media())
        self.assertTrue(ok)
        self.assertEqual(detail, "desktop-panel-legacy-fallback")
        self.assertEqual(self.caller.methods(), [
            "SetDynamicWallpaperTransient", "SetDynamicWallpaper"])
        self.assertEqual(self.caller.calls[1].values,
                         (os.path.realpath(self.video),))
        self.assertTrue(any("older panels copy the video" in line
                            for line in logs.output))

    def test_video_transient_rejected_falls_back_to_legacy_panel(self):
        self.caller.queue(WPS.DESKTOP_SERVICE,
                          "SetDynamicWallpaperTransient",
                          (True, None, FakeVariant((False,))))
        ok, detail = self.run_switch(self.video_media())
        self.assertTrue(ok)
        self.assertEqual(detail, "desktop-panel-legacy-fallback")
        self.assertEqual(self.caller.methods(), [
            "SetDynamicWallpaperTransient", "SetDynamicWallpaper"])

    def test_video_both_methods_fail(self):
        self.caller.queue(WPS.DESKTOP_SERVICE,
                          "SetDynamicWallpaperTransient",
                          (False, "transient boom", None))
        self.caller.queue(WPS.DESKTOP_SERVICE, "SetDynamicWallpaper",
                          (False, "legacy boom", None))
        with self.assertLogs(LOG_NAME, level="WARNING") as logs:
            ok, detail = self.run_switch(self.video_media())
        self.assertFalse(ok)
        self.assertIn("transient boom", detail)
        self.assertIn("legacy boom", detail)
        self.assertEqual(self.caller.methods(), [
            "SetDynamicWallpaperTransient", "SetDynamicWallpaper"])
        self.assertTrue(any("fallback failed" in line
                            for line in logs.output))

    def test_video_both_methods_rejected(self):
        self.caller.queue(WPS.DESKTOP_SERVICE,
                          "SetDynamicWallpaperTransient",
                          (True, None, FakeVariant((False,))))
        self.caller.queue(WPS.DESKTOP_SERVICE, "SetDynamicWallpaper",
                          (True, None, FakeVariant((False,))))
        ok, detail = self.run_switch(self.video_media())
        self.assertFalse(ok)
        self.assertIn("SetDynamicWallpaperTransient", detail)
        self.assertIn("SetDynamicWallpaper", detail)
        self.assertIn("rejected by desktop panel", detail)
        self.assertEqual(self.caller.methods(), [
            "SetDynamicWallpaperTransient", "SetDynamicWallpaper"])

    def test_video_invalid_content_no_call(self):
        media = self.video_media()
        self.content_fn = lambda p: "text/plain"
        ok, detail = self.run_switch(media)
        self.assertFalse(ok)
        self.assertIn("not detected as a video", detail)
        self.assertEqual(self.caller.calls, [])

    def test_video_missing_or_unreadable_no_call(self):
        media = self.video_media()
        os.unlink(media.path)
        ok, detail = self.run_switch(media)
        self.assertFalse(ok)
        self.assertIn("no longer exists", detail)
        self.assertEqual(self.caller.calls, [])

    def test_cancel_pending_delegates(self):
        switcher = self.make_switcher()
        switcher.cancel_pending()
        self.assertTrue(self.caller.cancelled)

    # -- lock syncer -------------------------------------------------------

    def test_lock_syncer_accepts_video_path(self):
        caller = FakeDBusCaller()
        syncer = WPS.LockWallpaperSyncer(caller=caller)
        results = []
        syncer.sync(os.path.realpath(self.video),
                    lambda ok, detail: results.append((ok, detail)),
                    kind=WPS.MEDIA_KIND_VIDEO)
        self.assertEqual(results, [(True, "top.gxde.Lock")])
        self.assertEqual(len(caller.calls), 1)
        call = caller.calls[0]
        self.assertEqual(call.service, WPS.LOCK_SERVICE)
        self.assertEqual(call.method, "SetLockWallpaperOverride")
        self.assertEqual(call.values, (os.path.realpath(self.video),))

    def test_lock_syncer_video_does_not_fall_back_to_greeter(self):
        caller = FakeDBusCaller()
        caller.queue(WPS.LOCK_SERVICE, "SetLockWallpaperOverride",
                     (False, "lock boom", None))
        syncer = WPS.LockWallpaperSyncer(caller=caller)
        results = []
        syncer.sync(os.path.realpath(self.video),
                    lambda ok, detail: results.append((ok, detail)),
                    kind=WPS.MEDIA_KIND_VIDEO)
        self.assertEqual(results, [(False, "lock boom")])
        self.assertEqual(caller.methods(), ["SetLockWallpaperOverride"])
        self.assertEqual(caller.calls[0].service, WPS.LOCK_SERVICE)

    def test_lock_syncer_image_still_falls_back_to_greeter(self):
        caller = FakeDBusCaller()
        caller.queue(WPS.LOCK_SERVICE, "SetLockWallpaperOverride",
                     (False, "lock boom", None))
        syncer = WPS.LockWallpaperSyncer(caller=caller)
        results = []
        syncer.sync(os.path.realpath(self.image),
                    lambda ok, detail: results.append((ok, detail)),
                    kind=WPS.MEDIA_KIND_IMAGE)
        self.assertEqual(results, [(True, "top.gxde.DisplayManager")])
        self.assertEqual(caller.methods(), [
            "SetLockWallpaperOverride", "SetLockWallpaperOverride"])
        self.assertEqual(caller.calls[1].service, WPS.GREETER_LOCK_SERVICE)

    # -- helpers -----------------------------------------------------------

    def test_path_to_file_uri(self):
        self.assertEqual(
            WPS.path_to_file_uri("/tmp/a b#ü%z.png"),
            "file:///tmp/a%20b%23%C3%BC%25z.png")
        self.assertEqual(WPS.path_to_file_uri("/tmp/x.png"),
                         "file:///tmp/x.png")

    def test_variant_to_bool(self):
        self.assertIsNone(WPS._variant_to_bool(None))
        self.assertIsNone(WPS._variant_to_bool(FakeVariant(())))
        self.assertIs(WPS._variant_to_bool(FakeVariant((True,))), True)
        self.assertIs(WPS._variant_to_bool(FakeVariant((False,))), False)
        self.assertIs(WPS._variant_to_bool(FakeVariant(False)), False)
        self.assertIsNone(WPS._variant_to_bool(FakeVariant(("x",))))
        self.assertIsNone(WPS._variant_to_bool(object()))

    def test_variant_to_bool_real_gvariant(self):
        GLib = WPS._ensure_gi()[1]
        self.assertIs(WPS._variant_to_bool(GLib.Variant("(b)", (True,))), True)
        self.assertIs(WPS._variant_to_bool(GLib.Variant("(b)", (False,))),
                      False)


# ---------------------------------------------------------------------------
# Daemon runtime: login, wakeup, timers, config monitor, retries
# ---------------------------------------------------------------------------

class DaemonTests(BaseCase):
    def setUp(self):
        super().setUp()
        WPS._ensure_gi()
        self.config = self.path("config")
        self.pics = self.path("pics")
        self.other_pics = self.path("other-pics")
        self.run_dir = self.path("run")
        self.custom = self.path("custom")
        self.sys = self.path("sys")
        self.vids = self.path("vids")
        for directory in [self.config, self.pics, self.other_pics,
                          self.run_dir, self.custom, self.sys, self.vids]:
            os.makedirs(directory, exist_ok=True)
        self.a = self.make_pic("pics/a.png")
        self.b = self.make_pic("pics/b.png")
        self.c = self.make_pic("pics/c.png")
        self.other = self.make_pic("other-pics/o.png")
        self._daemons = []

    def tearDown(self):
        for daemon in self._daemons:
            try:
                daemon.stop()
            except Exception:
                pass
        super().tearDown()

    def make_engine(self, rng_seed=1, content_type_fn=None,
                    system_dirs=None):
        return WPS.SlideshowEngine(
            self.config,
            system_dirs=self.sys if system_dirs is None else system_dirs,
            custom_dir=self.custom,
            content_type_fn=content_type_fn,
            rng=random.Random(rng_seed),
        )

    def make_daemon(self, source, order="sequential", policy="",
                    session_id="session-1", session_fn=None,
                    switcher=None, login_watcher=None, dry_run=False,
                    debounce_ms=40, engine=None,
                    lock_follow=None,
                    fallback_default_paths=(), fallback_builtin_dirs=(),
                    black_cache_dir=None, fallback_log_interval=0.0,
                    appearance_settings=None, dynamic_wallpaper_path=None,
                    dynamic_wallpaper_paths=None,
                    manual_source_path=None, manual_source_paths=None,
                    lock_syncer=None, lock_override_path=None,
                    manual_suppress_seconds=0.05, manual_debounce_ms=30,
                    video_self_event_ttl_seconds=(
                        WPS.DEFAULT_VIDEO_SELF_EVENT_TTL_SECONDS)):
        os.makedirs(self.config, exist_ok=True)
        self.write_settings(self.config, source, order,
                            lock_follow=lock_follow)
        engine = engine or self.make_engine()
        policy_source = FakePolicySource(policy)
        switcher = switcher if switcher is not None else FakeSwitcher()
        daemon = WPS.SlideshowDaemon(
            engine,
            policy_source,
            switcher=switcher,
            dry_run=dry_run,
            runtime_dir=self.run_dir,
            debounce_ms=debounce_ms,
            session_id_fn=session_fn or (lambda: session_id),
            login_watcher=login_watcher,
            fallback_default_paths=fallback_default_paths,
            fallback_builtin_dirs=fallback_builtin_dirs,
            black_cache_dir=(black_cache_dir if black_cache_dir is not None
                             else self.path("cache")),
            fallback_log_interval=fallback_log_interval,
            appearance_settings=appearance_settings,
            dynamic_wallpaper_path=(
                dynamic_wallpaper_path if dynamic_wallpaper_path is not None
                else self.path("dde-file-manager", "dynamicWallpaper")),
            dynamic_wallpaper_paths=dynamic_wallpaper_paths,
            manual_source_path=(
                manual_source_path if manual_source_path is not None
                else self.path("dde-file-manager",
                               "lastWallpaperSource.json")),
            manual_source_paths=manual_source_paths,
            lock_syncer=lock_syncer,
            lock_override_path=(
                lock_override_path if lock_override_path is not None
                else self.path("gxde-lock", "lock-wallpaper-override")),
            manual_suppress_seconds=manual_suppress_seconds,
            manual_debounce_ms=manual_debounce_ms,
            video_self_event_ttl_seconds=video_self_event_ttl_seconds,
        )
        self._daemons.append(daemon)
        return daemon, policy_source, switcher

    def black_path(self):
        return os.path.realpath(WPS.black_png_path(self.path("cache")))

    # -- login -------------------------------------------------------------

    def test_login_switches_once_and_writes_marker(self):
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="login",
            session_id="sid-1")
        daemon.start()
        self.assertEqual(len(switcher.switches), 1)
        self.assertEqual(switcher.switches[0].path,
                         os.path.realpath(self.a))
        marker = os.path.join(self.run_dir,
                              "gxde-daemon-wallpaper-slideshow-login")
        with open(marker, "r", encoding="utf-8") as handle:
            self.assertEqual(handle.read().strip(), "sid-1")
        self.assertEqual(daemon._timer_id, 0)
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state["last_file"], os.path.realpath(self.a))
        pump_for(1.1)
        self.assertEqual(len(switcher.switches), 1)

    def test_login_same_session_skips(self):
        marker = os.path.join(self.run_dir,
                              "gxde-daemon-wallpaper-slideshow-login")
        write_text(marker, "sid-1")
        self.write_state(self.config, {
            "version": 1, "source": "dir:" + self.pics,
            "order": "sequential", "last_change": 10,
            "last_file": os.path.realpath(self.a),
            "showed": [os.path.realpath(self.a)],
        })
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="login",
            session_id="sid-1")
        with self.assertLogs(LOG_NAME, level="INFO") as logs:
            daemon.start()
        self.assertEqual(switcher.switches, [])
        self.assertTrue(any("already handled" in line for line in logs.output))
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state["last_file"], os.path.realpath(self.a))

    def test_login_new_session_switches_and_updates_marker(self):
        marker = os.path.join(self.run_dir,
                              "gxde-daemon-wallpaper-slideshow-login")
        write_text(marker, "sid-old")
        self.write_state(self.config, {
            "version": 1, "source": "dir:" + self.pics,
            "order": "sequential", "last_change": 10,
            "last_file": os.path.realpath(self.a),
            "showed": [os.path.realpath(self.a)],
        })
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="login",
            session_id="sid-new")
        daemon.start()
        self.assertEqual(len(switcher.switches), 1)
        self.assertEqual(switcher.switches[0].path,
                         os.path.realpath(self.b))
        with open(marker, "r", encoding="utf-8") as handle:
            self.assertEqual(handle.read().strip(), "sid-new")

    def test_login_empty_pool_marks_session_without_crash(self):
        empty = self.path("empty")
        os.makedirs(empty, exist_ok=True)
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + empty, "sequential", policy="login",
            session_id="sid-empty")
        with self.assertLogs(LOG_NAME, level="WARNING") as logs:
            daemon.start()
        # Empty pool triggers the all-invalid fallback chain; the test helper
        # injects no default/builtin candidates, so the generated black PNG is
        # applied and playlist state is not created or modified.
        self.assertEqual([m.path for m in switcher.switches],
                         [self.black_path()])
        self.assertTrue(os.path.isfile(self.black_path()))
        marker = os.path.join(self.run_dir,
                              "gxde-daemon-wallpaper-slideshow-login")
        with open(marker, "r", encoding="utf-8") as handle:
            self.assertEqual(handle.read().strip(), "sid-empty")
        self.assertFalse(os.path.exists(
            os.path.join(self.config, "slideshow-state.json")))
        self.assertTrue(any("empty" in line or "no usable candidate" in line
                            for line in logs.output))

    def test_login_dry_run_no_switcher_call_but_state_and_marker(self):
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="login",
            session_id="sid-dry", dry_run=True)
        with self.assertLogs(LOG_NAME, level="INFO") as logs:
            daemon.start()
        self.assertEqual(switcher.switches, [])
        self.assertTrue(any("DRY_RUN" in line for line in logs.output))
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state["last_file"], os.path.realpath(self.a))
        marker = os.path.join(self.run_dir,
                              "gxde-daemon-wallpaper-slideshow-login")
        with open(marker, "r", encoding="utf-8") as handle:
            self.assertEqual(handle.read().strip(), "sid-dry")

    # -- wakeup ------------------------------------------------------------

    def test_wakeup_policy_subscribes_and_switches_on_resume(self):
        watcher = FakeLoginWatcher()
        daemon, policy, switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="wakeup",
            login_watcher=watcher)
        daemon.start()
        self.assertEqual(watcher.ensure_calls, 1)
        self.assertEqual(switcher.switches, [])
        self.assertEqual(daemon._timer_id, 0)
        daemon._on_system_resumed()
        self.assertEqual(len(switcher.switches), 1)
        self.assertEqual(switcher.switches[0].path,
                         os.path.realpath(self.a))
        daemon._on_system_resumed()
        self.assertEqual(len(switcher.switches), 2)
        # Policy switched away from wakeup: resume is ignored.
        policy.emit("")
        daemon._on_system_resumed()
        self.assertEqual(len(switcher.switches), 2)
        daemon.stop()
        self.assertTrue(watcher.closed)

    def test_wakeup_subscription_failure_logs_and_continues(self):
        watcher = FakeLoginWatcher(subscribed=False)
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="wakeup",
            login_watcher=watcher)
        with self.assertLogs(LOG_NAME, level="WARNING") as logs:
            daemon.start()
        self.assertTrue(any("subscription unavailable" in line
                            for line in logs.output))
        daemon._on_system_resumed()
        self.assertEqual(len(switcher.switches), 1)

    def test_login_policy_does_not_subscribe_wakeup(self):
        watcher = FakeLoginWatcher()
        daemon, _policy, _switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="login",
            login_watcher=watcher)
        daemon.start()
        self.assertEqual(watcher.ensure_calls, 0)

    def test_login1_sleep_watcher(self):
        bus = FakeBus()
        calls = []
        watcher = WPS.Login1SleepWatcher(lambda: calls.append(1),
                                         bus_getter=lambda: bus)
        self.assertTrue(watcher.ensure_subscribed())
        self.assertEqual(bus.subscribe_args[0], "org.freedesktop.login1")
        self.assertEqual(bus.subscribe_args[1],
                         "org.freedesktop.login1.Manager")
        self.assertEqual(bus.subscribe_args[2], "PrepareForSleep")
        self.assertEqual(bus.subscribe_args[3], "/org/freedesktop/login1")
        self.assertTrue(watcher.ensure_subscribed())
        self.assertEqual(watcher._subscription_id, 42)

        # before=true (suspend) does not trigger; before=false (resume) does.
        bus.callback(None, None, None, None, None,
                     FakeVariant((True,)), None)
        self.assertEqual(calls, [])
        bus.callback(None, None, None, None, None,
                     FakeVariant((False,)), None)
        self.assertEqual(calls, [1])
        with self.assertLogs(LOG_NAME, level="WARNING"):
            bus.callback(None, None, None, None, None,
                         FakeVariant(()), None)
        watcher.close()
        self.assertEqual(bus.unsubscribed, [42])
        self.assertEqual(watcher._subscription_id, 0)

    def test_login1_sleep_watcher_bus_unavailable(self):
        def broken_bus():
            raise RuntimeError("no system bus")

        watcher = WPS.Login1SleepWatcher(lambda: None,
                                         bus_getter=broken_bus)
        with self.assertLogs(LOG_NAME, level="WARNING") as logs:
            self.assertFalse(watcher.ensure_subscribed())
        self.assertTrue(any("Cannot connect to system bus" in line
                            for line in logs.output))

    # -- interval timers ---------------------------------------------------

    def test_timer_waits_before_first_switch_then_repeats(self):
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="1")
        daemon.start()
        self.assertEqual(switcher.switches, [])
        self.assertNotEqual(daemon._timer_id, 0)
        self.assertTrue(pump_until(lambda: len(switcher.switches) >= 1,
                                   timeout=2.5))
        self.assertEqual(switcher.switches[0].path,
                         os.path.realpath(self.a))
        self.assertTrue(pump_until(lambda: len(switcher.switches) >= 2,
                                   timeout=2.5))
        self.assertEqual(switcher.switches[1].path,
                         os.path.realpath(self.b))
        daemon.stop()
        count = len(switcher.switches)
        pump_for(1.2)
        self.assertEqual(len(switcher.switches), count)

    def test_policy_change_rearms_and_disables_timer(self):
        daemon, policy, switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="60")
        daemon.start()
        self.assertNotEqual(daemon._timer_id, 0)
        self.assertEqual(switcher.switches, [])
        policy.emit("1")
        self.assertEqual(len(switcher.switches), 0)
        self.assertTrue(pump_until(lambda: len(switcher.switches) >= 1,
                                   timeout=2.5))
        policy.emit("")
        self.assertEqual(daemon._timer_id, 0)
        count = len(switcher.switches)
        pump_for(1.2)
        self.assertEqual(len(switcher.switches), count)
        # Re-enabling seconds waits N seconds again before switching.
        policy.emit("1")
        self.assertTrue(pump_until(lambda: len(switcher.switches) > count,
                                   timeout=2.5))
        self.assertEqual(daemon._timer_id != 0, True)

    def test_timer_empty_pool_does_not_crash_or_write_state(self):
        empty = self.path("empty")
        os.makedirs(empty, exist_ok=True)
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + empty, "sequential", policy="1")
        with self.assertLogs(LOG_NAME, level="WARNING") as logs:
            daemon.start()
            pump_for(1.9)
        self.assertGreaterEqual(len(switcher.switches), 1)
        self.assertTrue(all(m.path == self.black_path()
                            for m in switcher.switches))
        self.assertTrue(os.path.isfile(self.black_path()))
        self.assertFalse(os.path.exists(
            os.path.join(self.config, "slideshow-state.json")))
        self.assertTrue(any("empty" in line or "no usable candidate" in line
                            for line in logs.output))
        daemon.stop()

    def test_invalid_policy_is_off(self):
        daemon, policy, switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="not-a-policy")
        with self.assertLogs(LOG_NAME, level="WARNING") as logs:
            daemon.start()
        self.assertEqual(daemon._timer_id, 0)
        self.assertEqual(switcher.switches, [])
        self.assertTrue(any("Invalid wallpaper-slideshow policy" in line
                            for line in logs.output))
        policy.emit("0")
        self.assertEqual(daemon._timer_id, 0)
        self.assertEqual(switcher.switches, [])

    # -- config file monitor ----------------------------------------------

    def test_config_change_source_resets_state_and_reschedules_timer(self):
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="1", debounce_ms=40)
        daemon.start()
        self.assertEqual(switcher.switches, [])
        # Change source/order before the first timer tick.
        self.write_settings(self.config, "dir:" + self.other_pics, "reverse")
        state_path = os.path.join(self.config, "slideshow-state.json")
        reset_state = {
            "version": 1, "source": "dir:" + self.other_pics,
            "order": "reverse", "last_change": 0,
            "last_file": "", "showed": [],
        }

        def state_was_reset():
            if not os.path.exists(state_path):
                return False
            try:
                state = read_json(state_path)
            except (OSError, ValueError):
                return False
            return (state.get("source") == "dir:" + self.other_pics
                    and state.get("order") == "reverse"
                    and state.get("last_file") == ""
                    and state.get("showed") == [])

        self.assertTrue(pump_until(state_was_reset, timeout=2.0))
        self.assertTrue(pump_until(
            lambda: len(switcher.switches) >= 1, timeout=2.5))
        self.assertEqual(switcher.switches[0].path,
                         os.path.realpath(self.other))
        state = read_json(state_path)
        self.assertEqual(state["source"], "dir:" + self.other_pics)
        self.assertEqual(state["order"], "reverse")
        self.assertEqual(state["last_file"], os.path.realpath(self.other))
        # Only one switch happened, from the new source.
        self.assertEqual(len(switcher.switches), 1)
        daemon.stop()

    def test_config_change_order_only_resets_state(self):
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="60", debounce_ms=40)
        daemon.start()
        daemon.request_switch("manual")
        self.assertEqual(len(switcher.switches), 1)
        self.assertEqual(switcher.switches[0].path,
                         os.path.realpath(self.a))
        state_path = os.path.join(self.config, "slideshow-state.json")
        self.write_settings(self.config, "dir:" + self.pics, "reverse")
        self.assertTrue(pump_until(
            lambda: (os.path.exists(state_path)
                     and read_json(state_path).get("order") == "reverse"
                     and read_json(state_path).get("last_file") == ""),
            timeout=2.0))
        state = read_json(state_path)
        self.assertEqual(state["source"], "dir:" + self.pics)
        self.assertEqual(state["showed"], [])
        daemon.request_switch("manual")
        self.assertEqual(switcher.switches[1].path,
                         os.path.realpath(self.c))
        daemon.stop()

    def test_categories_change_keeps_state(self):
        self.write_categories(self.config, [
            {"name": "cat1", "paths": [self.a]},
        ])
        daemon, _policy, switcher = self.make_daemon(
            "category:cat1", "sequential", policy="", debounce_ms=40)
        daemon.start()
        daemon.request_switch("manual")
        self.assertEqual(switcher.switches[0].path,
                         os.path.realpath(self.a))
        state_path = os.path.join(self.config, "slideshow-state.json")
        before = read_json(state_path)
        self.write_categories(self.config, [
            {"name": "cat1", "paths": [self.a, self.b]},
        ])
        pump_for(0.4)
        after = read_json(state_path)
        self.assertEqual(before, after)
        daemon.request_switch("manual")
        self.assertEqual(switcher.switches[1].path,
                         os.path.realpath(self.b))
        final_state = read_json(state_path)
        self.assertEqual(final_state["showed"],
                         [os.path.realpath(self.a), os.path.realpath(self.b)])

    # -- apply failure fallback / round handling ---------------------------

    def test_failed_candidate_continues_to_next_in_round(self):
        switcher = FakeSwitcher(switch_results=[
            (False, "panel returned false"), (True, "ok")])
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="",
            switcher=switcher)
        with self.assertLogs(LOG_NAME, level="WARNING") as logs:
            daemon.start()
            self.assertTrue(daemon.request_switch("manual"))
        self.assertEqual([m.path for m in switcher.switches],
                         [os.path.realpath(self.a), os.path.realpath(self.b)])
        self.assertFalse(daemon._pending)
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state["last_file"], os.path.realpath(self.b))
        self.assertEqual(state["showed"], [os.path.realpath(self.b)])
        self.assertTrue(any("panel returned false" in line
                            for line in logs.output))
        self.assertTrue(any("trying next candidate" in line
                            for line in logs.output))
        # User files are never deleted by the plugin.
        self.assertTrue(os.path.exists(self.a))
        self.assertTrue(os.path.exists(self.b))

    def test_video_failure_moves_to_next_candidate(self):
        clip = write_bytes(self.path("vids/clip.mp4"), b"fake-video")
        fallback = self.make_pic("vids/fallback.png")
        content_fn = lambda p: ("video/mp4" if p.endswith(".mp4")
                                else WPS.default_content_type(p))
        switcher = FakeSwitcher(switch_results=[
            (False, "panel/decode failure"), (True, "ok")])
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.vids, "sequential", policy="", switcher=switcher,
            engine=self.make_engine(content_type_fn=content_fn))
        with self.assertLogs(LOG_NAME, level="WARNING") as logs:
            daemon.start()
            daemon.request_switch("manual")
        # "clip.mp4" sorts before "fallback.png" (c < f): video fails, image
        # candidate succeeds in the same round.
        self.assertEqual([(m.kind, m.path) for m in switcher.switches], [
            ("video", os.path.realpath(clip)),
            ("image", os.path.realpath(fallback)),
        ])
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state["last_file"], os.path.realpath(fallback))
        self.assertEqual(state["showed"], [os.path.realpath(fallback)])
        self.assertTrue(any("panel/decode failure" in line
                            for line in logs.output))

    def test_sequential_skips_multiple_failures_and_advances(self):
        switcher = FakeSwitcher(switch_results=[
            (False, "fail a"), (False, "fail b"), (True, "ok c")])
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="",
            switcher=switcher)
        with self.assertLogs(LOG_NAME, level="WARNING"):
            daemon.start()
            self.assertTrue(daemon.request_switch("manual"))
        self.assertEqual([m.path for m in switcher.switches], [
            os.path.realpath(self.a), os.path.realpath(self.b),
            os.path.realpath(self.c)])
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state["last_file"], os.path.realpath(self.c))
        self.assertEqual(state["showed"], [os.path.realpath(self.c)])
        self.assertEqual(len(switcher.switches), 3)

    def test_reverse_skips_failures_and_advances(self):
        switcher = FakeSwitcher(switch_results=[
            (False, "fail c"), (True, "ok b")])
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.pics, "reverse", policy="",
            switcher=switcher)
        daemon.start()
        self.assertTrue(daemon.request_switch("manual"))
        self.assertEqual([m.path for m in switcher.switches], [
            os.path.realpath(self.c), os.path.realpath(self.b)])
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state["order"], "reverse")
        self.assertEqual(state["last_file"], os.path.realpath(self.b))
        self.assertEqual(state["showed"], [os.path.realpath(self.b)])

    def test_random_marks_failed_candidates_in_showed(self):
        switcher = FakeSwitcher(switch_results=[
            (False, "random failure"), (True, "ok")])
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.pics, "random", policy="",
            switcher=switcher, engine=self.make_engine(rng_seed=7))
        with self.assertLogs(LOG_NAME, level="WARNING"):
            daemon.start()
            self.assertTrue(daemon.request_switch("manual"))
        self.assertEqual(len(switcher.switches), 2)
        failed = switcher.switches[0].path
        applied = switcher.switches[1].path
        self.assertNotEqual(failed, applied)
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state["last_file"], applied)
        self.assertEqual(set(state["showed"]), {failed, applied})
        # Next round resumes with the remaining image; the failed candidate is
        # not retried immediately while other candidates remain.
        self.assertTrue(daemon.request_switch("manual"))
        self.assertEqual(len(switcher.switches), 3)
        third = switcher.switches[2].path
        self.assertNotIn(third, {failed, applied})
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state["last_file"], third)
        self.assertEqual(set(state["showed"]), {failed, applied, third})

    def test_all_candidates_fail_keeps_previous_state(self):
        self.write_settings(self.config, "dir:" + self.pics, "sequential")
        previous = {
            "version": 1, "source": "dir:" + self.pics,
            "order": "sequential", "last_change": 123456,
            "last_file": os.path.realpath(self.a),
            "showed": [os.path.realpath(self.a)],
        }
        self.write_state(self.config, previous)
        switcher = FakeSwitcher(auto="fail")
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="",
            switcher=switcher)
        with self.assertLogs(LOG_NAME, level="ERROR") as logs:
            daemon.start()
            self.assertTrue(daemon.request_switch("manual"))
        # Starting after previous last_file=a: tries b, c, then wraps to a;
        # all fail, so the fallback chain runs (black PNG also fails here).
        self.assertEqual([m.path for m in switcher.switches[:3]], [
            os.path.realpath(self.b), os.path.realpath(self.c),
            os.path.realpath(self.a)])
        self.assertEqual(len(switcher.switches), 4)
        self.assertEqual(switcher.switches[3].path, self.black_path())
        self.assertFalse(daemon._pending)
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state, previous)
        self.assertTrue(any("All 3 wallpaper candidate(s)" in line
                            for line in logs.output))
        self.assertTrue(any("Fallback chain exhausted" in line
                            for line in logs.output))
        # A second trigger is still bounded (no infinite loop) and state stays.
        with self.assertLogs(LOG_NAME, level="ERROR"):
            self.assertTrue(daemon.request_switch("manual"))
        self.assertEqual(len(switcher.switches), 8)
        self.assertEqual(
            read_json(os.path.join(self.config, "slideshow-state.json")),
            previous)
        for path in (self.a, self.b, self.c):
            self.assertTrue(os.path.exists(path))

    def test_all_candidates_fail_without_prior_state(self):
        switcher = FakeSwitcher(auto="fail")
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="",
            switcher=switcher)
        with self.assertLogs(LOG_NAME, level="ERROR") as logs:
            daemon.start()
            self.assertTrue(daemon.request_switch("manual"))
        self.assertEqual([m.path for m in switcher.switches[:3]], [
            os.path.realpath(self.a), os.path.realpath(self.b),
            os.path.realpath(self.c)])
        self.assertEqual(len(switcher.switches), 4)
        self.assertEqual(switcher.switches[3].path, self.black_path())
        self.assertFalse(os.path.exists(
            os.path.join(self.config, "slideshow-state.json")))
        self.assertTrue(any("All 3 wallpaper candidate(s)" in line
                            for line in logs.output))
        self.assertFalse(daemon._pending)

    def test_candidate_disappearing_after_resolution_is_skipped(self):
        class DeletingSwitcher(FakeSwitcher):
            """Deletes the second candidate after pool resolution."""

            def __init__(self, victim):
                super().__init__()
                self.victim = victim
                self.attempted_files = []

            def switch(self, media, callback):
                self.attempted_files.append(
                    (media.path, os.path.exists(media.path)))
                if len(self.attempted_files) == 1:
                    os.unlink(self.victim)
                    callback(False, "first apply failed")
                elif not os.path.exists(media.path):
                    callback(False, "file no longer exists: %s" % media.path)
                else:
                    callback(True, "ok")

        switcher = DeletingSwitcher(self.b)
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="",
            switcher=switcher)
        daemon.start()
        with self.assertLogs(LOG_NAME, level="WARNING"):
            daemon.request_switch("manual")
        # b vanished after pool resolution: the round snapshot still attempts
        # it once (as a failed candidate), then moves on to c.
        self.assertEqual(switcher.attempted_files, [
            (os.path.realpath(self.a), True),
            (os.path.realpath(self.b), False),
            (os.path.realpath(self.c), True),
        ])
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state["last_file"], os.path.realpath(self.c))
        self.assertEqual(state["showed"], [os.path.realpath(self.c)])
        # The plugin itself never deletes user files.
        self.assertTrue(os.path.exists(self.a))
        self.assertTrue(os.path.exists(self.c))

    def test_config_change_during_pending_success_does_not_overwrite_state(self):
        switcher = FakeSwitcher(auto=None)
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="60",
            switcher=switcher, debounce_ms=40)
        daemon.start()
        self.assertTrue(daemon.request_switch("manual"))
        self.assertEqual(len(switcher.switches), 1)
        self.write_settings(self.config, "dir:" + self.other_pics, "reverse")
        state_path = os.path.join(self.config, "slideshow-state.json")
        self.assertTrue(pump_until(
            lambda: (os.path.exists(state_path)
                     and read_json(state_path).get("source")
                     == "dir:" + self.other_pics
                     and read_json(state_path).get("last_file") == ""),
            timeout=2.0))
        media, callback = switcher.pending.pop(0)
        callback(True, "ok")
        self.assertFalse(daemon._pending)
        state = read_json(state_path)
        self.assertEqual(state["source"], "dir:" + self.other_pics)
        self.assertEqual(state["order"], "reverse")
        self.assertEqual(state["last_file"], "")
        self.assertEqual(state["showed"], [])
        self.assertEqual(len(switcher.switches), 1)

    def test_config_change_during_pending_failure_aborts_round(self):
        switcher = FakeSwitcher(auto=None)
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="60",
            switcher=switcher, debounce_ms=40)
        daemon.start()
        self.assertTrue(daemon.request_switch("manual"))
        self.write_settings(self.config, "dir:" + self.other_pics, "reverse")
        state_path = os.path.join(self.config, "slideshow-state.json")
        self.assertTrue(pump_until(
            lambda: (os.path.exists(state_path)
                     and read_json(state_path).get("source")
                     == "dir:" + self.other_pics),
            timeout=2.0))
        media, callback = switcher.pending.pop(0)
        callback(False, "failed after config change")
        self.assertFalse(daemon._pending)
        # No further attempts from the stale round's pool.
        self.assertEqual(len(switcher.switches), 1)
        state = read_json(state_path)
        self.assertEqual(state["source"], "dir:" + self.other_pics)
        self.assertEqual(state["last_file"], "")
        self.assertEqual(state["showed"], [])
        # A new trigger uses the new configuration.
        self.assertTrue(daemon.request_switch("manual"))
        self.assertEqual(len(switcher.switches), 2)
        self.assertEqual(switcher.switches[1].path,
                         os.path.realpath(self.other))

    def test_empty_pool_keeps_state_and_applies_fallback(self):
        empty = self.path("empty")
        os.makedirs(empty, exist_ok=True)
        self.write_settings(self.config, "dir:" + empty, "sequential")
        previous = {
            "version": 1, "source": "dir:" + empty, "order": "sequential",
            "last_change": 55, "last_file": "/kept.png",
            "showed": ["/kept.png"],
        }
        self.write_state(self.config, previous)
        switcher = FakeSwitcher(auto="success")
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + empty, "sequential", policy="", switcher=switcher)
        with self.assertLogs(LOG_NAME, level="WARNING") as logs:
            daemon.start()
            self.assertTrue(daemon.request_switch("manual"))
        self.assertEqual([m.path for m in switcher.switches],
                         [self.black_path()])
        self.assertTrue(os.path.isfile(self.black_path()))
        self.assertFalse(daemon._pending)
        self.assertEqual(
            read_json(os.path.join(self.config, "slideshow-state.json")),
            previous)
        self.assertTrue(any("empty" in line or "fallback" in line
                            for line in logs.output))

    def test_overlapping_trigger_is_skipped_while_pending(self):
        switcher = FakeSwitcher(auto=None)
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="",
            switcher=switcher)
        daemon.start()
        self.assertTrue(daemon.request_switch("manual"))
        self.assertEqual(len(switcher.switches), 1)
        with self.assertLogs(LOG_NAME, level="INFO") as logs:
            self.assertFalse(daemon.request_switch("manual"))
        self.assertEqual(len(switcher.switches), 1)
        self.assertTrue(any("still in progress" in line
                            for line in logs.output))
        media, callback = switcher.pending.pop(0)
        callback(True, "done")
        self.assertFalse(daemon._pending)
        self.assertTrue(daemon.request_switch("manual"))
        self.assertEqual(len(switcher.switches), 2)

    def test_dry_run_request_switch_does_not_call_switcher(self):
        class ExplodingSwitcher(FakeSwitcher):
            def switch(self, media, callback):
                raise AssertionError("switcher must not be called in dry-run")

        switcher = ExplodingSwitcher()
        daemon, _policy, _switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="", dry_run=True,
            switcher=switcher)
        daemon.start()
        self.assertTrue(daemon.request_switch("manual"))
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state["last_file"], os.path.realpath(self.a))

    def test_stop_is_idempotent_and_cancels_sources(self):
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="1")
        daemon.start()
        self.assertNotEqual(daemon._timer_id, 0)
        daemon.stop()
        self.assertEqual(daemon._timer_id, 0)
        self.assertTrue(switcher.cancel_count >= 1)
        daemon.stop()
        self.assertEqual(daemon._timer_id, 0)


    # -- all-invalid fallback chain (daemon) -------------------------------

    def test_fallback_default_valid_preferred(self):
        default = self.make_pic("fallback/default.png")
        desktop = self.make_pic("fallback/desktop.png")
        builtin = self.make_pic("builtin/x.png")
        switcher = FakeSwitcher(auto="success")
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.vids, "sequential", policy="",
            switcher=switcher, fallback_default_paths=[default, desktop],
            fallback_builtin_dirs=[self.path("builtin")])
        with self.assertLogs(LOG_NAME, level="INFO") as logs:
            daemon.start()
            self.assertTrue(daemon.request_switch("manual"))
        self.assertEqual([m.path for m in switcher.switches],
                         [os.path.realpath(default)])
        self.assertEqual(switcher.switches[0].kind, "image")
        self.assertFalse(os.path.exists(self.black_path()))
        self.assertFalse(os.path.exists(
            os.path.join(self.config, "slideshow-state.json")))
        self.assertTrue(any("fallback" in line for line in logs.output))
        for path in (default, desktop, builtin):
            self.assertTrue(os.path.isfile(path))

    def test_fallback_first_default_apply_fails_tries_second(self):
        first = self.make_pic("fallback/first.png")
        second = self.make_pic("fallback/second.png")
        builtin = self.make_pic("builtin/x.png")
        switcher = FakeSwitcher(switch_results=[
            (False, "first default apply failed"), (True, "ok")])
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.vids, "sequential", policy="",
            switcher=switcher, fallback_default_paths=[first, second],
            fallback_builtin_dirs=[self.path("builtin")])
        daemon.start()
        self.assertTrue(daemon.request_switch("manual"))
        self.assertEqual([m.path for m in switcher.switches],
                         [os.path.realpath(first),
                          os.path.realpath(second)])
        self.assertNotIn(os.path.realpath(builtin),
                         [m.path for m in switcher.switches])
        self.assertFalse(os.path.exists(self.black_path()))

    def test_fallback_default_invalid_builtins_tried_one_by_one(self):
        missing = self.path("fallback/missing.jpg")
        corrupt = write_text(self.path("fallback/corrupt.jpg"),
                             "not an image\n")
        builtin1 = self.path("builtin1")
        builtin2 = self.path("builtin2")
        b1 = self.make_pic("builtin1/z.png")
        b2 = self.make_pic("builtin2/a.png")
        b3 = self.make_pic("builtin1/m.png")
        write_text(self.path("builtin1/broken.jpg"), "bad")
        write_text(self.path("builtin1/readme.txt"), "ignored")
        valid_sorted = sorted(os.path.realpath(p) for p in [b1, b2, b3])
        switcher = FakeSwitcher(switch_results=[
            (False, "first builtin apply failed"), (True, "second ok")])
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.vids, "sequential", policy="",
            switcher=switcher,
            fallback_default_paths=[missing, corrupt],
            fallback_builtin_dirs=[builtin1, builtin2])
        with self.assertLogs(LOG_NAME, level="INFO") as logs:
            daemon.start()
            self.assertTrue(daemon.request_switch("manual"))
        # First built-in fails, second succeeds; the third is not attempted.
        self.assertEqual([m.path for m in switcher.switches],
                         valid_sorted[:2])
        self.assertTrue(all(m.kind == "image" for m in switcher.switches))
        self.assertFalse(os.path.exists(self.black_path()))
        self.assertFalse(os.path.exists(
            os.path.join(self.config, "slideshow-state.json")))
        self.assertTrue(any("fallback" in line for line in logs.output))
        for path in (b1, b2, b3):
            self.assertTrue(os.path.isfile(path))

    def test_fallback_builtins_all_fail_generates_black(self):
        builtin = self.make_pic("builtin/x.png")
        black = self.black_path()
        switcher = FakeSwitcher(switch_results=[
            (False, "builtin apply failed"), (True, "black applied")])
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.vids, "sequential", policy="",
            switcher=switcher, fallback_default_paths=[],
            fallback_builtin_dirs=[self.path("builtin")])
        with self.assertLogs(LOG_NAME, level="INFO") as logs:
            daemon.start()
            self.assertTrue(daemon.request_switch("manual"))
        self.assertEqual([m.path for m in switcher.switches],
                         [os.path.realpath(builtin), black])
        self.assertEqual(switcher.switches[1].kind, "image")
        self.assertTrue(os.path.isfile(black))
        self.assertEqual(WPS.default_content_type(black), "image/png")
        with open(black, "rb") as handle:
            self.assertTrue(handle.read(8), b"\x89PNG\r\n\x1a\n")
        self.assertFalse(os.path.exists(
            os.path.join(self.config, "slideshow-state.json")))
        self.assertTrue(any("fallback" in line for line in logs.output))
        # Nothing is copied into the custom wallpaper library.
        self.assertEqual(os.listdir(self.custom), [])

    def test_fallback_black_regenerated_when_corrupt(self):
        black = self.black_path()
        write_text(black, "corrupt-cache")
        switcher = FakeSwitcher(auto="success")
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.vids, "sequential", policy="",
            switcher=switcher, fallback_default_paths=[],
            fallback_builtin_dirs=[])
        daemon.start()
        self.assertTrue(daemon.request_switch("manual"))
        self.assertEqual([m.path for m in switcher.switches], [black])
        self.assertEqual(WPS.default_content_type(black), "image/png")
        with open(black, "rb") as handle:
            data = handle.read()
        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertNotEqual(data, b"corrupt-cache")

    def test_fallback_all_fail_logs_error_without_crash(self):
        switcher = FakeSwitcher(auto="fail")
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.vids, "sequential", policy="",
            switcher=switcher, fallback_default_paths=[],
            fallback_builtin_dirs=[])
        with self.assertLogs(LOG_NAME, level="ERROR") as logs:
            daemon.start()
            self.assertTrue(daemon.request_switch("manual"))
        self.assertEqual([m.path for m in switcher.switches],
                         [self.black_path()])
        self.assertTrue(os.path.isfile(self.black_path()))
        self.assertFalse(daemon._pending)
        self.assertFalse(os.path.exists(
            os.path.join(self.config, "slideshow-state.json")))
        self.assertTrue(any("Fallback chain exhausted" in line
                            for line in logs.output))

    def test_fallback_logs_are_rate_limited(self):
        switcher = FakeSwitcher(auto="fail")
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.vids, "sequential", policy="",
            switcher=switcher, fallback_default_paths=[],
            fallback_builtin_dirs=[], fallback_log_interval=60.0)
        daemon.start()
        with self.assertLogs(LOG_NAME, level="INFO") as logs:
            self.assertTrue(daemon.request_switch("manual"))
            self.assertTrue(daemon.request_switch("manual"))
        start_lines = [line for line in logs.output
                       if "trying fallback chain" in line]
        exhausted_lines = [line for line in logs.output
                           if "Fallback chain exhausted" in line]
        self.assertEqual(len(start_lines), 1, logs.output)
        self.assertEqual(len(exhausted_lines), 1, logs.output)
        self.assertEqual(len(switcher.switches), 2)

    def test_fallback_preserves_playlist_state_and_resumes(self):
        self.write_settings(self.config, "dir:" + self.pics, "sequential")
        previous = {
            "version": 1, "source": "dir:" + self.pics,
            "order": "sequential", "last_change": 123456,
            "last_file": os.path.realpath(self.a),
            "showed": [os.path.realpath(self.a)],
        }
        self.write_state(self.config, previous)
        default = self.make_pic("fallback/default.png")
        switcher = FakeSwitcher(switch_results=[
            (False, "b failed"), (False, "c failed"), (False, "a failed"),
            (True, "fallback default applied"), (True, "b applied")])
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="",
            switcher=switcher, fallback_default_paths=[default],
            fallback_builtin_dirs=[])
        with self.assertLogs(LOG_NAME, level="ERROR"):
            daemon.start()
            self.assertTrue(daemon.request_switch("manual"))
        self.assertEqual([m.path for m in switcher.switches], [
            os.path.realpath(self.b), os.path.realpath(self.c),
            os.path.realpath(self.a), os.path.realpath(default)])
        # Fallback must not overwrite last_file/showed/playlist progress.
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state, previous)
        # Once the playlist works again, it resumes after the previous
        # last_file (a -> b), not from the fallback wallpaper.
        self.assertTrue(daemon.request_switch("manual"))
        self.assertEqual(switcher.switches[-1].path,
                         os.path.realpath(self.b))
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state["last_file"], os.path.realpath(self.b))
        self.assertEqual(state["showed"],
                         [os.path.realpath(self.a), os.path.realpath(self.b)])
        self.assertNotEqual(state["last_change"], 123456)
        self.assertNotIn(os.path.realpath(default), state["showed"])

    def test_fallback_black_uses_transient_and_does_not_copy(self):
        caller = FakeDBusCaller()
        settings = FakeSettings()
        switcher = WPS.WallpaperSwitcher(
            caller=caller, appearance_settings=settings,
            content_type_fn=WPS.default_content_type)
        daemon, _policy, _switcher = self.make_daemon(
            "dir:" + self.vids, "sequential", policy="",
            switcher=switcher, fallback_default_paths=[],
            fallback_builtin_dirs=[])
        daemon.start()
        self.assertTrue(daemon.request_switch("manual"))
        self.assertEqual(caller.methods(),
                         ["SetDynamicWallpaperTransient",
                          "SetWallpaperTransient"])
        self.assertEqual(caller.calls[0].values, ("",))
        self.assertEqual(caller.calls[1].values, (self.black_path(),))
        self.assertNotIn("SetWallpaper", caller.methods())
        self.assertNotIn("SetDynamicWallpaper", caller.methods())
        self.assertEqual(settings.set_calls, [])
        self.assertTrue(os.path.isfile(self.black_path()))
        self.assertTrue(self.black_path().startswith(
            os.path.realpath(self.path("cache"))))
        self.assertEqual(os.listdir(self.custom), [])

    # -- manual wallpaper change interaction --------------------------------

    def test_manual_static_in_pool_sequential_updates_state_and_timer(self):
        fake_app = FakeAppearanceSettings()
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="60",
            appearance_settings=fake_app)
        daemon.start()
        old_timer = daemon._timer_id
        self.assertNotEqual(old_timer, 0)
        with self.assertLogs(LOG_NAME, level="INFO") as logs:
            fake_app.emit_uris([WPS.path_to_file_uri(
                os.path.realpath(self.b))])
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state["last_file"], os.path.realpath(self.b))
        self.assertEqual(state["showed"], [])
        self.assertNotEqual(daemon._timer_id, 0)
        self.assertNotEqual(daemon._timer_id, old_timer)
        self.assertTrue(any("External manual wallpaper change detected" in line
                            for line in logs.output))
        self.assertTrue(any("Manual wallpaper is in the current pool" in line
                            for line in logs.output))
        # Next trigger continues from the manual wallpaper (b -> c).
        with self.assertLogs(LOG_NAME, level="INFO"):
            self.assertTrue(daemon.request_switch("manual"))
        self.assertEqual(switcher.switches[-1].path,
                         os.path.realpath(self.c))
        # The plugin never copies the manual image; user files stay in place.
        self.assertEqual(os.listdir(self.custom), [])
        self.assertTrue(os.path.isfile(self.b))

    def test_manual_static_in_pool_random_adds_to_showed(self):
        fake_app = FakeAppearanceSettings()
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.pics, "random", policy="60",
            appearance_settings=fake_app,
            engine=self.make_engine(rng_seed=7))
        daemon.start()
        old_timer = daemon._timer_id
        fake_app.emit_uris([WPS.path_to_file_uri(
            os.path.realpath(self.b))])
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state["last_file"], os.path.realpath(self.b))
        self.assertIn(os.path.realpath(self.b), state["showed"])
        self.assertNotEqual(daemon._timer_id, old_timer)
        self.assertTrue(daemon.request_switch("manual"))
        selected = switcher.switches[-1].path
        self.assertNotEqual(selected, os.path.realpath(self.b))
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state["last_file"], selected)
        self.assertIn(os.path.realpath(self.b), state["showed"])
        self.assertIn(selected, state["showed"])

    def test_manual_outside_pool_auto_added_to_dir_source(self):
        self.write_settings(self.config, "dir:" + self.pics, "sequential")
        previous = {
            "version": 1, "source": "dir:" + self.pics,
            "order": "sequential", "last_change": 77,
            "last_file": os.path.realpath(self.a),
            "showed": [os.path.realpath(self.a)],
        }
        self.write_state(self.config, previous)
        external = self.make_pic("outside/ext.png")
        fake_app = FakeAppearanceSettings()
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="60",
            appearance_settings=fake_app)
        daemon.start()
        old_timer = daemon._timer_id
        with self.assertLogs(LOG_NAME, level="INFO") as logs:
            fake_app.emit_uris([WPS.path_to_file_uri(
                os.path.realpath(external))])
            copied = os.path.realpath(self.path("pics/ext.png"))
            self.assertTrue(pump_until(
                lambda: os.path.exists(copied)
                and read_json(os.path.join(
                    self.config, "slideshow-state.json")).get("last_file")
                == copied,
                timeout=2.0))
        # Scheme A: external manual image < 100 MiB is copied into dir: source
        # and becomes the manual playlist state; original stays untouched.
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state["last_file"], copied)
        self.assertNotEqual(state, previous)
        self.assertTrue(os.path.isfile(external))
        self.assertFalse(os.path.islink(copied))
        self.assertEqual(read_bytes(copied), read_bytes(external))
        self.assertNotEqual(daemon._timer_id, old_timer)
        self.assertNotEqual(daemon._timer_id, 0)
        self.assertTrue(any("Auto-add added" in line
                            for line in logs.output))
        self.assertTrue(daemon.request_switch("manual"))
        # ext.png sorts after a/b/c; sequential wraps to a.png.
        self.assertEqual(switcher.switches[-1].path, os.path.realpath(self.a))

    def test_manual_outside_pool_with_source_all_not_auto_added(self):
        self.write_settings(self.config, "all", "sequential")
        previous = {
            "version": 1, "source": "all", "order": "sequential",
            "last_change": 77, "last_file": os.path.realpath(self.a),
            "showed": [os.path.realpath(self.a)],
        }
        self.write_state(self.config, previous)
        self.write_folders(self.config, [self.pics])
        external = self.make_pic("outside/ext.png")
        fake_app = FakeAppearanceSettings()
        daemon, _policy, switcher = self.make_daemon(
            "all", "sequential", policy="60",
            appearance_settings=fake_app)
        daemon.start()
        old_timer = daemon._timer_id
        with self.assertLogs(LOG_NAME, level="INFO") as logs:
            fake_app.emit_uris([WPS.path_to_file_uri(
                os.path.realpath(external))])
        # Scheme A: all/system/custom do not auto-add to a category/folder.
        self.assertFalse(os.path.exists(self.path("pics/ext.png")))
        self.assertEqual(
            read_json(os.path.join(self.config, "slideshow-state.json")),
            previous)
        self.assertNotEqual(daemon._timer_id, old_timer)
        self.assertTrue(any("not in the current pool" in line
                            for line in logs.output))
        self.assertTrue(daemon.request_switch("manual"))
        self.assertEqual(switcher.switches[-1].path,
                         os.path.realpath(self.b))

    def test_manual_numeric_timer_restarts_full_interval(self):
        fake_app = FakeAppearanceSettings()
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="1",
            appearance_settings=fake_app, manual_suppress_seconds=0.0)
        daemon.start()
        old_timer = daemon._timer_id
        time.sleep(0.5)
        fake_app.emit_uris([WPS.path_to_file_uri(
            os.path.realpath(self.b))])
        manual_time = time.monotonic()
        self.assertNotEqual(daemon._timer_id, old_timer)
        # The old 1s timer (due ~0.5s after the manual change) must not fire.
        time.sleep(0.65)
        self.assertEqual(switcher.switches, [])
        self.assertTrue(pump_until(lambda: len(switcher.switches) >= 1,
                                   timeout=1.2))
        self.assertEqual(switcher.switches[0].path,
                         os.path.realpath(self.c))
        self.assertGreaterEqual(time.monotonic() - manual_time, 0.85)
        daemon.stop()

    def test_manual_login_policy_does_not_arm_timer(self):
        marker = os.path.join(self.run_dir,
                              "gxde-daemon-wallpaper-slideshow-login")
        write_text(marker, "sid-login")
        fake_app = FakeAppearanceSettings()
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="login",
            session_id="sid-login", appearance_settings=fake_app)
        daemon.start()
        self.assertEqual(daemon._timer_id, 0)
        self.assertEqual(switcher.switches, [])
        with self.assertLogs(LOG_NAME, level="INFO") as logs:
            fake_app.emit_uris([WPS.path_to_file_uri(
                os.path.realpath(self.b))])
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state["last_file"], os.path.realpath(self.b))
        self.assertEqual(daemon._timer_id, 0)
        self.assertEqual(switcher.switches, [])
        self.assertTrue(any("login policy has no interval timer" in line
                            for line in logs.output))

    def test_manual_wakeup_policy_does_not_arm_timer(self):
        watcher = FakeLoginWatcher()
        fake_app = FakeAppearanceSettings()
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="wakeup",
            appearance_settings=fake_app, login_watcher=watcher)
        daemon.start()
        self.assertEqual(watcher.ensure_calls, 1)
        self.assertEqual(daemon._timer_id, 0)
        with self.assertLogs(LOG_NAME, level="INFO") as logs:
            fake_app.emit_uris([WPS.path_to_file_uri(
                os.path.realpath(self.c))])
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state["last_file"], os.path.realpath(self.c))
        self.assertEqual(daemon._timer_id, 0)
        self.assertEqual(switcher.switches, [])
        self.assertTrue(any("wakeup policy has no interval timer" in line
                            for line in logs.output))

    def test_manual_video_via_dynamic_wallpaper_file(self):
        clip = write_bytes(self.path("vids/clip.mp4"), b"fake-video")
        content_fn = lambda p: ("video/mp4" if p.endswith(".mp4")
                                else WPS.default_content_type(p))
        dyn = self.path("dde-file-manager", "dynamicWallpaper")
        fake_app = FakeAppearanceSettings([
            WPS.path_to_file_uri(os.path.realpath(self.a))])
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.vids, "sequential", policy="60",
            engine=self.make_engine(content_type_fn=content_fn),
            appearance_settings=fake_app, dynamic_wallpaper_path=dyn,
            manual_debounce_ms=20)
        daemon.start()
        old_timer = daemon._timer_id
        with self.assertLogs(LOG_NAME, level="INFO") as logs:
            write_text(dyn, clip)
            self.assertTrue(pump_until(
                lambda: (os.path.exists(
                    os.path.join(self.config, "slideshow-state.json"))
                    and read_json(os.path.join(
                        self.config, "slideshow-state.json")).get("last_file")
                    == os.path.realpath(clip)),
                timeout=2.0))
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state["last_file"], os.path.realpath(clip))
        self.assertNotEqual(daemon._timer_id, old_timer)
        self.assertTrue(any("External manual wallpaper change detected" in line
                            for line in logs.output))
        self.assertEqual(switcher.switches, [])
        self.assertTrue(os.path.isfile(clip))

    def test_manual_event_prefers_valid_dynamic_video_over_static(self):
        clip = write_bytes(self.path("vids/clip.mp4"), b"fake-video")
        content_fn = lambda p: ("video/mp4" if p.endswith(".mp4")
                                else WPS.default_content_type(p))
        dyn = self.path("dde-file-manager", "dynamicWallpaper")
        write_text(dyn, clip)
        fake_app = FakeAppearanceSettings([
            WPS.path_to_file_uri(os.path.realpath(self.a))])
        daemon, _policy, _switcher = self.make_daemon(
            "dir:" + self.vids, "sequential", policy="60",
            engine=self.make_engine(content_type_fn=content_fn),
            appearance_settings=fake_app, dynamic_wallpaper_path=dyn)
        daemon.start()
        old_timer = daemon._timer_id
        # A static background-uris change happens while a valid manual video is
        # playing: the current actual wallpaper is the video.
        fake_app.emit_uris([WPS.path_to_file_uri(
            os.path.realpath(self.a))])
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state["last_file"], os.path.realpath(clip))
        self.assertNotEqual(daemon._timer_id, old_timer)

    def test_manual_copied_video_uses_original_marker_and_auto_adds(self):
        original = write_bytes(self.path("outside/original.mp4"),
                               b"fake-video")
        copied = write_bytes(self.path("copied/clip.mp4"), b"fake-video")
        content_fn = lambda p: ("video/mp4" if p.endswith(".mp4")
                                else WPS.default_content_type(p))
        dyn = self.path("dde-file-manager", "dynamicWallpaper")
        self.write_manual_source_marker(original, "video")
        fake_app = FakeAppearanceSettings([
            WPS.path_to_file_uri(os.path.realpath(self.a))])
        daemon, _policy, _switcher = self.make_daemon(
            "dir:" + self.vids, "sequential", policy="60",
            engine=self.make_engine(content_type_fn=content_fn),
            appearance_settings=fake_app, dynamic_wallpaper_path=dyn,
            manual_debounce_ms=20)
        daemon.start()
        old_timer = daemon._timer_id
        with self.assertLogs(LOG_NAME, level="INFO") as logs:
            write_text(dyn, copied)
            added = os.path.realpath(self.path("vids/original.mp4"))
            self.assertTrue(pump_until(
                lambda: os.path.exists(added)
                and read_json(os.path.join(
                    self.config, "slideshow-state.json")).get("last_file")
                == added,
                timeout=2.0))
        # The marker names the original outside file (same content as the
        # copied dynamic config); scheme A copies it into dir: source under
        # its original filename and updates playlist state.
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state["last_file"],
                         os.path.realpath(self.path("vids/original.mp4")))
        self.assertTrue(os.path.isfile(original))
        self.assertTrue(os.path.isfile(copied))
        self.assertTrue(os.path.isfile(self.path("vids/original.mp4")))
        self.assertFalse(os.path.islink(
            self.path("vids/original.mp4")))
        self.assertNotEqual(daemon._timer_id, 0)
        self.assertNotEqual(daemon._timer_id, old_timer)
        self.assertTrue(any("Auto-add added" in line
                            for line in logs.output))

    def test_self_apply_events_ignored_and_external_detected_later(self):
        class SelfEventSwitcher(FakeSwitcher):
            def __init__(self, appearance, dynamic_path):
                super().__init__(auto="success")
                self.appearance = appearance
                self.dynamic_path = dynamic_path

            def switch(self, media, callback):
                self.appearance.emit_uris([
                    WPS.path_to_file_uri(media.path)])
                write_text(self.dynamic_path, media.path)
                super().switch(media, callback)

        fake_app = FakeAppearanceSettings()
        dyn = self.path("dde-file-manager", "dynamicWallpaper")
        switcher = SelfEventSwitcher(fake_app, dyn)
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="60",
            switcher=switcher, appearance_settings=fake_app,
            dynamic_wallpaper_path=dyn, manual_suppress_seconds=0.3,
            manual_debounce_ms=20)
        daemon.start()
        old_timer = daemon._timer_id
        with self.assertLogs(LOG_NAME, level="INFO") as logs:
            self.assertTrue(daemon.request_switch("manual"))
            pump_for(0.25)
        self.assertEqual(len(switcher.switches), 1)
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state["last_file"], os.path.realpath(self.a))
        self.assertEqual(daemon._timer_id, old_timer)
        self.assertFalse(any("External manual wallpaper change detected" in line
                             for line in logs.output))
        # After the suppression window an external manual change is detected.
        pump_for(0.25)
        fake_app.emit_uris([WPS.path_to_file_uri(
            os.path.realpath(self.b))])
        state = read_json(os.path.join(self.config, "slideshow-state.json"))
        self.assertEqual(state["last_file"], os.path.realpath(self.b))
        self.assertNotEqual(daemon._timer_id, old_timer)

    def test_manual_reselect_previously_applied_image_after_suppression(self):
        class SelfEventSwitcher(FakeSwitcher):
            def __init__(self, appearance, dynamic_path):
                super().__init__(auto="success")
                self.appearance = appearance
                self.dynamic_path = dynamic_path

            def switch(self, media, callback):
                self.appearance.emit_uris([
                    WPS.path_to_file_uri(media.path)])
                write_text(self.dynamic_path, media.path)
                super().switch(media, callback)

        fake_app = FakeAppearanceSettings()
        dyn = self.path("dde-file-manager", "dynamicWallpaper")
        switcher = SelfEventSwitcher(fake_app, dyn)
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="60",
            switcher=switcher, appearance_settings=fake_app,
            dynamic_wallpaper_path=dyn, manual_suppress_seconds=0.05,
            manual_debounce_ms=20)
        daemon.start()
        state_path = os.path.join(self.config, "slideshow-state.json")
        # Apply a then b (self-applied events must not be treated as manual).
        self.assertTrue(daemon.request_switch("manual"))
        pump_for(0.08)
        self.assertEqual(read_json(state_path)["last_file"],
                         os.path.realpath(self.a))
        self.assertTrue(daemon.request_switch("manual"))
        pump_for(0.08)
        self.assertEqual(read_json(state_path)["last_file"],
                         os.path.realpath(self.b))

        # Wait beyond the self-apply suppression window, then manually
        # re-select a previously slideshow-applied image (a).
        pump_for(0.25)
        timer_before = daemon._timer_id
        with self.assertLogs(LOG_NAME, level="INFO") as logs:
            fake_app.emit_uris([WPS.path_to_file_uri(
                os.path.realpath(self.a))])
        state = read_json(state_path)
        self.assertEqual(state["last_file"], os.path.realpath(self.a))
        self.assertNotEqual(daemon._timer_id, timer_before)
        self.assertTrue(any("External manual wallpaper change detected" in line
                            for line in logs.output))
        self.assertEqual(len(switcher.switches), 2)

    def test_self_apply_video_event_ttl_then_manual_reselect(self):
        clip = write_bytes(self.path("vids/clip.mp4"), b"fake-video")
        content_fn = lambda p: ("video/mp4" if p.endswith(".mp4")
                                else WPS.default_content_type(p))
        dyn = self.path("dde-file-manager", "dynamicWallpaper")

        class VideoSelfEventSwitcher(FakeSwitcher):
            def __init__(self, dynamic_path):
                super().__init__(auto="success")
                self.dynamic_path = dynamic_path

            def switch(self, media, callback):
                write_text(self.dynamic_path, media.path)
                super().switch(media, callback)

        switcher = VideoSelfEventSwitcher(dyn)
        fake_app = FakeAppearanceSettings()
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.vids, "sequential", policy="60",
            switcher=switcher, engine=self.make_engine(
                content_type_fn=content_fn),
            appearance_settings=fake_app, dynamic_wallpaper_path=dyn,
            manual_suppress_seconds=0.25, manual_debounce_ms=20,
            video_self_event_ttl_seconds=1.2)
        daemon.start()
        old_timer = daemon._timer_id
        with self.assertLogs(LOG_NAME, level="INFO") as logs:
            self.assertTrue(daemon.request_switch("manual"))
            pump_for(0.2)
            self.assertEqual(len(switcher.switches), 1)
            self.assertEqual(switcher.switches[0].path,
                             os.path.realpath(clip))
            self.assertEqual(daemon._timer_id, old_timer)
            self.assertFalse(any(
                "External manual wallpaper change detected" in line
                for line in logs.output))

            # Beyond the suppression window but inside the video self-event
            # TTL: the panel's asynchronous dynamicWallpaper rewrite is still
            # ignored.
            pump_for(0.2)  # ~0.4s after apply
            write_text(dyn, clip)
            pump_for(0.15)
            self.assertEqual(daemon._timer_id, old_timer)
            self.assertFalse(any(
                "External manual wallpaper change detected" in line
                for line in logs.output))

            # After the TTL expires, re-selecting the same video manually is
            # recognized (state updated and timer reset), not permanently
            # ignored.
            pump_for(1.0)  # ~1.55s after apply > TTL 1.2s
            write_text(dyn, clip)
            pump_for(0.2)
            self.assertNotEqual(daemon._timer_id, old_timer)
            state = read_json(
                os.path.join(self.config, "slideshow-state.json"))
            self.assertEqual(state["last_file"], os.path.realpath(clip))

        external_logs = [line for line in logs.output
                         if "External manual wallpaper change detected" in line]
        self.assertGreaterEqual(len(external_logs), 1)

    def test_dynamic_wallpaper_dual_paths_home_and_xdg_detected(self):
        clip_home = write_bytes(self.path("vids/home-clip.mp4"),
                                b"fake-home-video")
        clip_xdg = write_bytes(self.path("vids/xdg-clip.mp4"),
                               b"fake-xdg-video")
        content_fn = lambda p: ("video/mp4" if p.endswith(".mp4")
                                else WPS.default_content_type(p))
        home_cfg = self.path("home-dyn", "GXDE", "dde-file-manager",
                             "dynamicWallpaper")
        xdg_cfg = self.path("xdg-dyn", "GXDE", "dde-file-manager",
                            "dynamicWallpaper")
        # Parent directories do not exist before start; the daemon must create
        # and watch both so future file creation is captured.
        fake_app = FakeAppearanceSettings()
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.vids, "sequential", policy="60",
            engine=self.make_engine(content_type_fn=content_fn),
            appearance_settings=fake_app,
            dynamic_wallpaper_paths=[home_cfg, xdg_cfg],
            manual_debounce_ms=20)
        daemon.start()
        state_path = os.path.join(self.config, "slideshow-state.json")
        self.assertTrue(os.path.isdir(os.path.dirname(home_cfg)))
        self.assertTrue(os.path.isdir(os.path.dirname(xdg_cfg)))
        old_timer = daemon._timer_id
        # Writer path ($HOME/.config) is detected.
        write_text(home_cfg, clip_home)
        self.assertTrue(pump_until(
            lambda: (os.path.exists(state_path)
                     and read_json(state_path).get("last_file")
                     == os.path.realpath(clip_home)),
            timeout=2.0))
        timer_after_home = daemon._timer_id
        self.assertNotEqual(timer_after_home, old_timer)
        # XDG-redirected path is detected as well.
        write_text(xdg_cfg, clip_xdg)
        self.assertTrue(pump_until(
            lambda: (read_json(state_path).get("last_file")
                     == os.path.realpath(clip_xdg)),
            timeout=2.0))
        self.assertNotEqual(daemon._timer_id, timer_after_home)
        self.assertEqual(switcher.switches, [])

    def test_dynamic_wallpaper_reads_newer_valid_across_paths(self):
        clip_home = write_bytes(self.path("vids/home-clip.mp4"),
                                b"fake-home-video")
        clip_xdg = write_bytes(self.path("vids/xdg-clip.mp4"),
                               b"fake-xdg-video")
        content_fn = lambda p: ("video/mp4" if p.endswith(".mp4")
                                else WPS.default_content_type(p))
        home_cfg = self.path("home-dyn", "GXDE", "dde-file-manager",
                             "dynamicWallpaper")
        xdg_cfg = self.path("xdg-dyn", "GXDE", "dde-file-manager",
                            "dynamicWallpaper")
        fake_app = FakeAppearanceSettings([
            WPS.path_to_file_uri(os.path.realpath(self.a))])
        daemon, _policy, _switcher = self.make_daemon(
            "dir:" + self.vids, "sequential", policy="60",
            engine=self.make_engine(content_type_fn=content_fn),
            appearance_settings=fake_app,
            dynamic_wallpaper_paths=[home_cfg, xdg_cfg])
        daemon.start()
        state_path = os.path.join(self.config, "slideshow-state.json")
        write_text(home_cfg, clip_home)
        write_text(xdg_cfg, clip_xdg)
        os.utime(home_cfg, (1000, 1000))
        os.utime(xdg_cfg, (2000, 2000))
        fake_app.emit_uris([WPS.path_to_file_uri(
            os.path.realpath(self.a))])
        self.assertEqual(read_json(state_path)["last_file"],
                         os.path.realpath(clip_xdg))

        # Newer valid home config wins.
        os.utime(xdg_cfg, (2000, 2000))
        os.utime(home_cfg, (3000, 3000))
        fake_app.emit_uris([WPS.path_to_file_uri(
            os.path.realpath(self.a))])
        self.assertEqual(read_json(state_path)["last_file"],
                         os.path.realpath(clip_home))

        # A newer config pointing to an invalid/missing video is ignored in
        # favour of the valid one.
        write_text(xdg_cfg, self.path("vids/missing.mp4"))
        os.utime(xdg_cfg, (4000, 4000))
        fake_app.emit_uris([WPS.path_to_file_uri(
            os.path.realpath(self.a))])
        self.assertEqual(read_json(state_path)["last_file"],
                         os.path.realpath(clip_home))

    # -- lock screen follows slideshow --------------------------------------

    def test_lock_follow_image_and_video_sync(self):
        mixed = self.path("mixed")
        os.makedirs(mixed, exist_ok=True)
        image = self.make_pic("mixed/a.png")
        clip = write_bytes(self.path("mixed/b.mp4"), b"fake-video")
        content_fn = lambda p: ("video/mp4" if p.endswith(".mp4")
                                else WPS.default_content_type(p))
        override = self.path("gxde-lock", "lock-wallpaper-override")
        syncer = FakeLockSyncer(override_path=override)
        daemon, _policy, _switcher = self.make_daemon(
            "dir:" + mixed, "sequential", policy="60",
            engine=self.make_engine(content_type_fn=content_fn),
            lock_follow=True, lock_syncer=syncer,
            lock_override_path=override)
        daemon.start()
        daemon.request_switch("manual")
        self.assertEqual(syncer.calls, [os.path.realpath(image)])
        self.assertEqual(open(override, "rb").read(),
                         open(image, "rb").read())
        lock_state = read_json(os.path.join(
            self.config, "lock-follow-state.json"))
        self.assertEqual(lock_state["kind"], WPS.MEDIA_KIND_IMAGE)
        self.assertEqual(lock_state["image"], os.path.realpath(image))
        self.assertEqual(lock_state["synced_hash"],
                         WPS.file_md5(image))
        self.assertEqual(lock_state["via"], "top.gxde.Lock")

        # Switching to a video syncs the lock media by source path without
        # copying the video into the override image.
        daemon.request_switch("manual")
        self.assertEqual(daemon.engine.state.last_file,
                         os.path.realpath(clip))
        self.assertEqual(syncer.calls,
                         [os.path.realpath(image), os.path.realpath(clip)])
        self.assertEqual(open(override, "rb").read(),
                         open(image, "rb").read())
        lock_state = read_json(os.path.join(
            self.config, "lock-follow-state.json"))
        self.assertEqual(lock_state["kind"], WPS.MEDIA_KIND_VIDEO)
        self.assertEqual(lock_state["image"], os.path.realpath(clip))
        self.assertEqual(lock_state["media"], os.path.realpath(clip))
        self.assertEqual(
            lock_state["synced_hash"],
            WPS.lock_media_fingerprint(os.path.realpath(clip),
                                       WPS.MEDIA_KIND_VIDEO))
        media_record = read_json(WPS.lock_media_metadata_path(override))
        self.assertEqual(media_record["path"], os.path.realpath(clip))
        self.assertEqual(media_record["kind"], WPS.MEDIA_KIND_VIDEO)
        self.assertFalse(daemon._check_lock_follow_manual_change())
        self.assertTrue(daemon.engine.settings.lock_follow)

        # Switching back to a static image syncs it again.
        daemon.request_switch("manual")
        self.assertEqual(syncer.calls,
                         [os.path.realpath(image), os.path.realpath(clip),
                          os.path.realpath(image)])
        self.assertEqual(open(override, "rb").read(),
                         open(image, "rb").read())
        self.assertEqual(read_json(os.path.join(
            self.config, "lock-follow-state.json"))["kind"],
            WPS.MEDIA_KIND_IMAGE)

    def test_lock_follow_manual_lock_change_disables_follow(self):
        override = self.path("gxde-lock", "lock-wallpaper-override")
        syncer = FakeLockSyncer(override_path=override)
        daemon, _policy, _switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="60",
            lock_follow=True, lock_syncer=syncer,
            lock_override_path=override)
        daemon.start()
        daemon.request_switch("manual")
        self.assertEqual(syncer.calls, [os.path.realpath(self.a)])
        self.assertTrue(daemon.engine.settings.lock_follow)

        manual_bytes = TINY_PNG + b"manual-lock"
        write_bytes(override, manual_bytes)
        self.assertTrue(daemon._check_lock_follow_manual_change())
        self.assertFalse(daemon.engine.settings.lock_follow)
        self.assertFalse(read_json(os.path.join(
            self.config, "slideshow.json")).get("lockFollow", True))
        self.assertFalse(os.path.exists(os.path.join(
            self.config, "lock-follow-state.json")))
        self.assertEqual(open(override, "rb").read(), manual_bytes)

        # Subsequent switches leave the manual lock-screen wallpaper alone.
        daemon.request_switch("manual")
        self.assertEqual(syncer.calls, [os.path.realpath(self.a)])
        self.assertEqual(open(override, "rb").read(), manual_bytes)
        self.assertFalse(daemon.engine.settings.lock_follow)

    def test_lock_follow_manual_lock_clear_disables_follow(self):
        override = self.path("gxde-lock", "lock-wallpaper-override")
        syncer = FakeLockSyncer(override_path=override)
        daemon, _policy, _switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="60",
            lock_follow=True, lock_syncer=syncer,
            lock_override_path=override)
        daemon.start()
        daemon.request_switch("manual")
        self.assertTrue(os.path.isfile(override))
        os.unlink(override)
        self.assertTrue(daemon._check_lock_follow_manual_change())
        self.assertFalse(daemon.engine.settings.lock_follow)
        self.assertFalse(os.path.exists(override))

    def test_lock_follow_monitor_detects_manual_lock_change(self):
        override = self.path("gxde-lock", "lock-wallpaper-override")
        syncer = FakeLockSyncer(override_path=override)
        fake_app = FakeAppearanceSettings([
            WPS.path_to_file_uri(os.path.realpath(self.a))])
        daemon, _policy, _switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="60",
            appearance_settings=fake_app, lock_follow=True,
            lock_syncer=syncer, lock_override_path=override)
        daemon.start()
        self.assertEqual(syncer.calls, [os.path.realpath(self.a)])
        self.assertTrue(daemon.engine.settings.lock_follow)
        # Let the monitor see our own sync (it must not disable follow).
        pump_for(0.4)
        self.assertTrue(daemon.engine.settings.lock_follow)

        # Externally changing the lock override is detected by the file
        # monitor and disables follow without touching the manual image.
        manual_bytes = TINY_PNG + b"external-manual-lock"
        write_bytes(override, manual_bytes)
        self.assertTrue(pump_until(
            lambda: not daemon.engine.settings.lock_follow, timeout=2.0))
        self.assertFalse(read_json(os.path.join(
            self.config, "slideshow.json")).get("lockFollow", True))
        self.assertFalse(os.path.exists(os.path.join(
            self.config, "lock-follow-state.json")))
        self.assertEqual(open(override, "rb").read(), manual_bytes)

    def test_lock_follow_monitor_detects_manual_video_lock_change(self):
        clip = write_bytes(self.path("vids/clip.mp4"), b"fake-video")
        manual_clip = write_bytes(self.path("vids/manual.mp4"),
                                  b"manual-video")
        content_fn = lambda p: ("video/mp4" if p.endswith(".mp4")
                                else WPS.default_content_type(p))
        override = self.path("gxde-lock", "lock-wallpaper-override")
        syncer = FakeLockSyncer(override_path=override)
        daemon, _policy, _switcher = self.make_daemon(
            "dir:" + self.vids, "sequential", policy="60",
            engine=self.make_engine(content_type_fn=content_fn),
            lock_follow=True, lock_syncer=syncer,
            lock_override_path=override)
        daemon.start()
        daemon.request_switch("manual")
        self.assertEqual(syncer.calls, [os.path.realpath(clip)])
        self.assertTrue(daemon.engine.settings.lock_follow)
        # Let the monitor see our own video media record (must not disable).
        pump_for(0.4)
        self.assertTrue(daemon.engine.settings.lock_follow)

        metadata_path = WPS.lock_media_metadata_path(override)
        write_json(metadata_path, {
            "version": 1,
            "path": os.path.realpath(manual_clip),
            "kind": WPS.MEDIA_KIND_VIDEO,
        })
        self.assertTrue(pump_until(
            lambda: not daemon.engine.settings.lock_follow, timeout=2.0))
        self.assertFalse(read_json(os.path.join(
            self.config, "slideshow.json")).get("lockFollow", True))
        self.assertFalse(os.path.exists(os.path.join(
            self.config, "lock-follow-state.json")))
        self.assertEqual(read_json(metadata_path)["path"],
                         os.path.realpath(manual_clip))

    def test_lock_follow_manual_static_desktop_syncs_lock(self):
        override = self.path("gxde-lock", "lock-wallpaper-override")
        syncer = FakeLockSyncer(override_path=override)
        fake_app = FakeAppearanceSettings()
        daemon, _policy, _switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="60",
            appearance_settings=fake_app,
            lock_follow=True, lock_syncer=syncer,
            lock_override_path=override, manual_debounce_ms=20,
            manual_suppress_seconds=0.0)
        daemon.start()
        daemon.request_switch("manual")
        self.assertEqual(syncer.calls, [os.path.realpath(self.a)])

        external = self.make_pic("outside/ext.png",
                                 TINY_PNG + b"external")
        fake_app.emit_uris([WPS.path_to_file_uri(
            os.path.realpath(external))])
        self.assertTrue(pump_until(
            lambda: syncer.calls and syncer.calls[-1]
            == os.path.realpath(external), timeout=2.0))
        self.assertEqual(open(override, "rb").read(),
                         open(external, "rb").read())
        self.assertTrue(daemon.engine.settings.lock_follow)

    def test_lock_follow_manual_video_syncs_lock(self):
        clip = write_bytes(self.path("vids/clip.mp4"), b"fake-video")
        content_fn = lambda p: ("video/mp4" if p.endswith(".mp4")
                                else WPS.default_content_type(p))
        override = self.path("gxde-lock", "lock-wallpaper-override")
        syncer = FakeLockSyncer(override_path=override)
        dyn = self.path("dde-file-manager", "dynamicWallpaper")
        fake_app = FakeAppearanceSettings([
            WPS.path_to_file_uri(os.path.realpath(self.a))])
        daemon, _policy, _switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="60",
            engine=self.make_engine(content_type_fn=content_fn),
            appearance_settings=fake_app, dynamic_wallpaper_path=dyn,
            lock_follow=True, lock_syncer=syncer,
            lock_override_path=override, manual_debounce_ms=20)
        daemon.start()
        # Startup syncs the current static image.
        self.assertEqual(syncer.calls, [os.path.realpath(self.a)])
        write_text(dyn, clip)
        self.assertTrue(pump_until(
            lambda: daemon.engine.state.last_file
            == os.path.realpath(self.path("pics/clip.mp4")), timeout=2.0))
        self.assertEqual(syncer.calls,
                         [os.path.realpath(self.a), os.path.realpath(clip)])
        self.assertEqual(open(override, "rb").read(),
                         open(self.a, "rb").read())
        lock_state = read_json(os.path.join(
            self.config, "lock-follow-state.json"))
        self.assertEqual(lock_state["kind"], WPS.MEDIA_KIND_VIDEO)
        self.assertEqual(lock_state["image"], os.path.realpath(clip))
        media_record = read_json(WPS.lock_media_metadata_path(override))
        self.assertEqual(media_record["path"], os.path.realpath(clip))
        self.assertEqual(media_record["kind"], WPS.MEDIA_KIND_VIDEO)
        self.assertTrue(daemon.engine.settings.lock_follow)

    def test_lock_follow_manual_video_lock_change_disables_follow(self):
        clip = write_bytes(self.path("vids/clip.mp4"), b"fake-video")
        manual_clip = write_bytes(self.path("vids/manual.mp4"),
                                  b"manual-video")
        content_fn = lambda p: ("video/mp4" if p.endswith(".mp4")
                                else WPS.default_content_type(p))
        override = self.path("gxde-lock", "lock-wallpaper-override")
        syncer = FakeLockSyncer(override_path=override)
        daemon, _policy, _switcher = self.make_daemon(
            "dir:" + self.vids, "sequential", policy="60",
            engine=self.make_engine(content_type_fn=content_fn),
            lock_follow=True, lock_syncer=syncer,
            lock_override_path=override)
        daemon.start()
        daemon.request_switch("manual")
        self.assertEqual(syncer.calls, [os.path.realpath(clip)])
        self.assertTrue(daemon.engine.settings.lock_follow)

        # Manually setting a different video through gxde-lock records its
        # source path in lock-wallpaper-media.json.
        metadata_path = WPS.lock_media_metadata_path(override)
        write_json(metadata_path, {
            "version": 1,
            "path": os.path.realpath(manual_clip),
            "kind": WPS.MEDIA_KIND_VIDEO,
        })
        self.assertTrue(daemon._check_lock_follow_manual_change())
        self.assertFalse(daemon.engine.settings.lock_follow)
        self.assertFalse(read_json(os.path.join(
            self.config, "slideshow.json")).get("lockFollow", True))
        self.assertFalse(os.path.exists(os.path.join(
            self.config, "lock-follow-state.json")))
        self.assertEqual(read_json(metadata_path)["path"],
                         os.path.realpath(manual_clip))

        # Follow is off, so later switches do not overwrite the manual video.
        daemon.request_switch("manual")
        self.assertEqual(syncer.calls, [os.path.realpath(clip)])
        self.assertEqual(read_json(metadata_path)["path"],
                         os.path.realpath(manual_clip))

    def test_lock_follow_manual_image_lock_change_after_video(self):
        clip = write_bytes(self.path("vids/clip.mp4"), b"fake-video")
        content_fn = lambda p: ("video/mp4" if p.endswith(".mp4")
                                else WPS.default_content_type(p))
        override = self.path("gxde-lock", "lock-wallpaper-override")
        syncer = FakeLockSyncer(override_path=override)
        daemon, _policy, _switcher = self.make_daemon(
            "dir:" + self.vids, "sequential", policy="60",
            engine=self.make_engine(content_type_fn=content_fn),
            lock_follow=True, lock_syncer=syncer,
            lock_override_path=override)
        daemon.start()
        daemon.request_switch("manual")
        self.assertEqual(syncer.calls, [os.path.realpath(clip)])
        self.assertEqual(read_json(os.path.join(
            self.config, "lock-follow-state.json"))["kind"],
            WPS.MEDIA_KIND_VIDEO)

        manual_image = TINY_PNG + b"manual-lock-image"
        write_bytes(override, manual_image)
        write_json(WPS.lock_media_metadata_path(override), {
            "version": 1,
            "path": override,
            "kind": WPS.MEDIA_KIND_IMAGE,
        })
        self.assertTrue(daemon._check_lock_follow_manual_change())
        self.assertFalse(daemon.engine.settings.lock_follow)
        self.assertEqual(read_bytes(override), manual_image)

    def test_lock_follow_manual_video_lock_clear_disables_follow(self):
        clip = write_bytes(self.path("vids/clip.mp4"), b"fake-video")
        content_fn = lambda p: ("video/mp4" if p.endswith(".mp4")
                                else WPS.default_content_type(p))
        override = self.path("gxde-lock", "lock-wallpaper-override")
        syncer = FakeLockSyncer(override_path=override)
        daemon, _policy, _switcher = self.make_daemon(
            "dir:" + self.vids, "sequential", policy="60",
            engine=self.make_engine(content_type_fn=content_fn),
            lock_follow=True, lock_syncer=syncer,
            lock_override_path=override)
        daemon.start()
        daemon.request_switch("manual")
        write_bytes(override, TINY_PNG)
        metadata_path = WPS.lock_media_metadata_path(override)
        os.unlink(metadata_path)
        os.unlink(override)
        self.assertTrue(daemon._check_lock_follow_manual_change())
        self.assertFalse(daemon.engine.settings.lock_follow)
        self.assertFalse(os.path.exists(metadata_path))

    def test_lock_follow_manual_video_lock_failure_retries(self):
        first = write_bytes(self.path("vids/first.mp4"), b"fake-video-1")
        second = write_bytes(self.path("vids/second.mp4"), b"fake-video-2")
        content_fn = lambda p: ("video/mp4" if p.endswith(".mp4")
                                else WPS.default_content_type(p))
        override = self.path("gxde-lock", "lock-wallpaper-override")
        syncer = FakeLockSyncer(
            override_path=override,
            results=[(False, "boom"), (True, "top.gxde.Lock")])
        daemon, _policy, _switcher = self.make_daemon(
            "dir:" + self.vids, "sequential", policy="60",
            engine=self.make_engine(content_type_fn=content_fn),
            lock_follow=True, lock_syncer=syncer,
            lock_override_path=override)
        daemon.start()
        daemon.request_switch("manual")
        self.assertEqual(syncer.calls, [os.path.realpath(first)])
        self.assertTrue(daemon.engine.settings.lock_follow)
        self.assertFalse(os.path.exists(os.path.join(
            self.config, "lock-follow-state.json")))

        daemon.request_switch("manual")
        self.assertEqual(syncer.calls,
                         [os.path.realpath(first), os.path.realpath(second)])
        lock_state = read_json(os.path.join(
            self.config, "lock-follow-state.json"))
        self.assertEqual(lock_state["kind"], WPS.MEDIA_KIND_VIDEO)
        self.assertEqual(lock_state["image"], os.path.realpath(second))
        self.assertTrue(daemon.engine.settings.lock_follow)

    def test_lock_follow_video_uses_lightweight_fingerprint(self):
        clip = write_bytes(self.path("vids/clip.mp4"), b"fake-video")
        content_fn = lambda p: ("video/mp4" if p.endswith(".mp4")
                                else WPS.default_content_type(p))
        override = self.path("gxde-lock", "lock-wallpaper-override")
        syncer = FakeLockSyncer(override_path=override)
        daemon, _policy, _switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="60",
            engine=self.make_engine(content_type_fn=content_fn),
            lock_follow=True, lock_syncer=syncer,
            lock_override_path=override)
        daemon.start()
        with unittest.mock.patch.object(
                WPS, "file_md5", wraps=WPS.file_md5) as md5:
            daemon._sync_lock_follow(clip, "test")
            self.assertEqual(md5.call_count, 0)
        lock_state = read_json(os.path.join(
            self.config, "lock-follow-state.json"))
        self.assertEqual(lock_state["kind"], WPS.MEDIA_KIND_VIDEO)
        self.assertTrue(lock_state["synced_hash"].startswith("stat:"))
        self.assertNotEqual(lock_state["synced_hash"],
                            WPS.file_md5(clip))

    def test_lock_follow_rejects_invalid_media(self):
        bad = write_bytes(self.path("vids/bad.mp4"), b"not-a-video")
        content_fn = lambda p: ("" if p.endswith("bad.mp4")
                                else WPS.default_content_type(p))
        override = self.path("gxde-lock", "lock-wallpaper-override")
        syncer = FakeLockSyncer(override_path=override)
        daemon, _policy, _switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="60",
            engine=self.make_engine(content_type_fn=content_fn),
            lock_follow=True, lock_syncer=syncer,
            lock_override_path=override)
        daemon.start()
        daemon._sync_lock_follow(bad, "test")
        self.assertEqual(syncer.calls, [])
        self.assertFalse(os.path.exists(os.path.join(
            self.config, "lock-follow-state.json")))
        self.assertTrue(daemon.engine.settings.lock_follow)

    def test_lock_follow_legacy_state_image_compatibility(self):
        override = self.path("gxde-lock", "lock-wallpaper-override")
        write_bytes(override, read_bytes(self.a))
        write_json(os.path.join(self.config, "lock-follow-state.json"), {
            "version": 1,
            "image": os.path.realpath(self.a),
            "synced_hash": WPS.file_md5(self.a),
            "via": "top.gxde.Lock",
            "updated": int(time.time()),
        })
        syncer = FakeLockSyncer(override_path=override)
        daemon, _policy, _switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="60",
            lock_follow=True, lock_syncer=syncer,
            lock_override_path=override)
        daemon.start()
        self.assertFalse(daemon._check_lock_follow_manual_change())
        self.assertTrue(daemon.engine.settings.lock_follow)

        write_bytes(override, TINY_PNG + b"legacy-manual")
        self.assertTrue(daemon._check_lock_follow_manual_change())
        self.assertFalse(daemon.engine.settings.lock_follow)

    def test_lock_follow_toggle_syncs_and_keeps_timer(self):
        override = self.path("gxde-lock", "lock-wallpaper-override")
        syncer = FakeLockSyncer(override_path=override)
        fake_app = FakeAppearanceSettings([
            WPS.path_to_file_uri(os.path.realpath(self.a))])
        daemon, _policy, _switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="60",
            appearance_settings=fake_app, lock_follow=False,
            lock_syncer=syncer, lock_override_path=override,
            debounce_ms=40)
        daemon.start()
        old_timer = daemon._timer_id
        self.assertEqual(syncer.calls, [])
        self.assertTrue(os.path.exists(os.path.join(
            self.config, "lock-follow-state.json")) is False)

        self.write_settings(self.config, "dir:" + self.pics, "sequential",
                            lock_follow=True)
        self.assertTrue(pump_until(
            lambda: syncer.calls == [os.path.realpath(self.a)],
            timeout=2.0))
        self.assertTrue(daemon.engine.settings.lock_follow)
        self.assertEqual(daemon._timer_id, old_timer)
        self.assertTrue(os.path.isfile(override))
        self.assertTrue(os.path.isfile(os.path.join(
            self.config, "lock-follow-state.json")))

        self.write_settings(self.config, "dir:" + self.pics, "sequential",
                            lock_follow=False)
        self.assertTrue(pump_until(
            lambda: not daemon.engine.settings.lock_follow, timeout=2.0))
        self.assertFalse(os.path.exists(os.path.join(
            self.config, "lock-follow-state.json")))
        self.assertEqual(daemon._timer_id, old_timer)
        self.assertTrue(daemon.engine.settings.lock_follow is False)
        self.assertTrue(os.path.isfile(override))

    def test_lock_follow_startup_syncs_current_static(self):
        override = self.path("gxde-lock", "lock-wallpaper-override")
        syncer = FakeLockSyncer(override_path=override)
        fake_app = FakeAppearanceSettings([
            WPS.path_to_file_uri(os.path.realpath(self.b))])
        daemon, _policy, _switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="60",
            appearance_settings=fake_app, lock_follow=True,
            lock_syncer=syncer, lock_override_path=override)
        daemon.start()
        self.assertEqual(syncer.calls, [os.path.realpath(self.b)])
        self.assertEqual(open(override, "rb").read(),
                         open(self.b, "rb").read())

    def test_lock_follow_sync_failure_retries_next_switch(self):
        override = self.path("gxde-lock", "lock-wallpaper-override")
        syncer = FakeLockSyncer(
            override_path=override,
            results=[(False, "boom"), (True, "top.gxde.Lock")])
        daemon, _policy, _switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="60",
            lock_follow=True, lock_syncer=syncer,
            lock_override_path=override)
        daemon.start()
        daemon.request_switch("manual")
        self.assertEqual(syncer.calls, [os.path.realpath(self.a)])
        self.assertTrue(daemon.engine.settings.lock_follow)
        self.assertFalse(os.path.exists(os.path.join(
            self.config, "lock-follow-state.json")))
        self.assertFalse(os.path.exists(override))

        daemon.request_switch("manual")
        self.assertEqual(syncer.calls,
                         [os.path.realpath(self.a), os.path.realpath(self.b)])
        self.assertTrue(os.path.isfile(override))
        self.assertEqual(open(override, "rb").read(),
                         open(self.b, "rb").read())
        self.assertTrue(daemon.engine.settings.lock_follow)

    def test_lock_follow_disabled_does_not_sync(self):
        override = self.path("gxde-lock", "lock-wallpaper-override")
        syncer = FakeLockSyncer(override_path=override)
        daemon, _policy, _switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="60",
            lock_follow=False, lock_syncer=syncer,
            lock_override_path=override)
        daemon.start()
        daemon.request_switch("manual")
        self.assertEqual(syncer.calls, [])
        self.assertFalse(os.path.exists(override))

    # -- scheme A: manual wallpaper auto-add ---------------------------------

    def test_auto_add_category_uses_marker_original_and_updates_state(self):
        self.write_categories(self.config, [
            {"name": "cat1", "paths": [self.a]},
        ])
        external = self.make_pic("outside/ext.png")
        persisted = write_bytes(
            self.path("persisted/ext.png"),
            read_bytes(external))
        self.write_manual_source_marker(external, "image")
        fake_app = FakeAppearanceSettings([
            WPS.path_to_file_uri(os.path.realpath(self.a))])
        daemon, _policy, switcher = self.make_daemon(
            "category:cat1", "sequential", policy="60",
            appearance_settings=fake_app)
        daemon.start()
        old_timer = daemon._timer_id
        state_path = os.path.join(self.config, "slideshow-state.json")
        with self.assertLogs(LOG_NAME, level="INFO") as logs:
            fake_app.emit_uris([WPS.path_to_file_uri(
                os.path.realpath(persisted))])
            self.assertTrue(pump_until(
                lambda: read_json(state_path).get("last_file")
                == os.path.realpath(external), timeout=2.0))
        raw = read_json(os.path.join(self.config, "categories.json"))
        paths = raw["categories"][0]["paths"]
        self.assertIn(external, paths)
        self.assertEqual(len(paths), 2)
        state = read_json(state_path)
        self.assertEqual(state["last_file"], os.path.realpath(external))
        self.assertNotEqual(daemon._timer_id, old_timer)
        self.assertEqual(switcher.switches, [])
        self.assertTrue(any("Auto-add added" in line for line in logs.output))
        self.assertTrue(os.path.isfile(external))
        self.assertTrue(os.path.isfile(persisted))

    def test_auto_add_folder_large_file_symlinks_original(self):
        original = self.path("outside/big.png")
        os.makedirs(os.path.dirname(original), exist_ok=True)
        with open(original, "wb") as handle:
            handle.write(TINY_PNG)
            handle.truncate(WPS.AUTO_ADD_SIZE_LIMIT_BYTES)
        fake_app = FakeAppearanceSettings([
            WPS.path_to_file_uri(os.path.realpath(self.a))])
        daemon, _policy, switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="60",
            appearance_settings=fake_app)
        daemon.start()
        state_path = os.path.join(self.config, "slideshow-state.json")
        with self.assertLogs(LOG_NAME, level="INFO") as logs:
            fake_app.emit_uris([WPS.path_to_file_uri(
                os.path.realpath(original))])
            self.assertTrue(pump_until(
                lambda: (os.path.exists(
                    self.path("pics/big.png"))
                    and read_json(state_path).get("last_file")
                    == os.path.realpath(original)),
                timeout=2.0))
        linked = self.path("pics/big.png")
        self.assertTrue(os.path.islink(linked))
        self.assertEqual(os.readlink(linked), os.path.realpath(original))
        self.assertTrue(os.path.isfile(original))
        self.assertTrue(any("Auto-add added" in line for line in logs.output))
        self.assertEqual(switcher.switches, [])

    def test_auto_add_skipped_when_slideshow_is_off(self):
        external = self.make_pic("outside/ext.png")
        fake_app = FakeAppearanceSettings([
            WPS.path_to_file_uri(os.path.realpath(self.a))])
        daemon, _policy, _switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="",
            appearance_settings=fake_app)
        daemon.start()
        with self.assertLogs(LOG_NAME, level="INFO") as logs:
            fake_app.emit_uris([WPS.path_to_file_uri(
                os.path.realpath(external))])
            pump_for(0.35)
        self.assertFalse(os.path.exists(self.path("pics/ext.png")))
        self.assertFalse(os.path.exists(
            os.path.join(self.config, "slideshow-state.json")))
        self.assertFalse(any("Auto-add" in line for line in logs.output))
        self.assertEqual(daemon._timer_id, 0)

    def test_auto_add_folder_uses_current_when_marker_mismatches(self):
        marker_original = self.make_pic("outside/marker.png")
        current = self.make_pic("outside/current.png",
                                TINY_PNG + b"different")
        self.write_manual_source_marker(marker_original, "image")
        fake_app = FakeAppearanceSettings([
            WPS.path_to_file_uri(os.path.realpath(self.a))])
        daemon, _policy, _switcher = self.make_daemon(
            "dir:" + self.pics, "sequential", policy="60",
            appearance_settings=fake_app)
        daemon.start()
        state_path = os.path.join(self.config, "slideshow-state.json")
        with self.assertLogs(LOG_NAME, level="INFO") as logs:
            fake_app.emit_uris([WPS.path_to_file_uri(
                os.path.realpath(current))])
            self.assertTrue(pump_until(
                lambda: (os.path.exists(self.path("pics/current.png"))
                         and read_json(state_path).get("last_file")
                         == os.path.realpath(
                             self.path("pics/current.png"))),
                timeout=2.0))
        self.assertFalse(os.path.exists(self.path("pics/marker.png")))
        self.assertTrue(any("does not match current" in line
                            for line in logs.output))


# ---------------------------------------------------------------------------
# GSettings schema handling and CLI entry point
# ---------------------------------------------------------------------------

class AutoAddHelperTests(BaseCase):
    """Pure helper tests for scheme A (marker, category/folder auto-add)."""

    def setUp(self):
        super().setUp()
        self.content = WPS.default_content_type
        self.config = self.path("config")
        os.makedirs(self.config, exist_ok=True)

    def test_marker_read_and_original_selection(self):
        original = self.make_pic("outside/original.png")
        persisted = write_bytes(self.path("persisted/current.png"),
                                read_bytes(original))
        marker = self.write_manual_source_marker(original, "image")
        markers = WPS.read_manual_source_markers([marker])
        self.assertEqual(len(markers), 1)
        path, origin = WPS.select_original_manual_source(
            persisted, markers, self.content)
        self.assertEqual(path, os.path.abspath(original))
        self.assertEqual(origin, "marker")

        # Canonical equality also selects the marker.
        path, origin = WPS.select_original_manual_source(
            os.path.realpath(original), markers, self.content)
        self.assertEqual(path, os.path.abspath(original))
        self.assertEqual(origin, "marker")

        # Kind mismatch or content mismatch falls back to the current path.
        other = self.make_pic("outside/other.png",
                              TINY_PNG + b"different")
        path, origin = WPS.select_original_manual_source(
            other, markers, self.content)
        self.assertEqual(path, os.path.abspath(other))
        self.assertEqual(origin, "current")
        video_marker = self.write_manual_source_marker(
            original, "video", marker_path=self.path("other-marker.json"))
        path, origin = WPS.select_original_manual_source(
            persisted, WPS.read_manual_source_markers([video_marker]),
            self.content)
        self.assertEqual(origin, "current")

        # Invalid markers are ignored without raising.
        bad_version = self.path("bad-version.json")
        write_json(bad_version, {"version": 2, "path": original,
                                 "kind": "image", "updated": 1})
        bad_kind = self.path("bad-kind.json")
        write_json(bad_kind, {"version": 1, "path": original,
                              "kind": "audio", "updated": 2})
        bad_path = self.path("bad-path.json")
        write_json(bad_path, {"version": 1, "path": "relative.png",
                              "kind": "image", "updated": 3})
        self.assertEqual(
            WPS.read_manual_source_markers(
                [bad_version, bad_kind, bad_path]), [])

        # Missing marker target falls back to current.
        missing = self.path("missing-marker.json")
        write_json(missing, {"version": 1,
                             "path": self.path("outside/gone.png"),
                             "kind": "image", "updated": 4})
        path, origin = WPS.select_original_manual_source(
            persisted, WPS.read_manual_source_markers([missing]),
            self.content)
        self.assertEqual(origin, "current")

    def test_category_auto_add_dedupe_and_preserves_fields(self):
        existing = self.make_pic("library/existing.png")
        external = self.make_pic("outside/photo.png")
        categories_path = os.path.join(self.config, "categories.json")
        write_json(categories_path, {
            "version": 1,
            "extra": "keep-me",
            "categories": [
                {"name": "cat1", "paths": [existing], "color": "red"},
                {"name": "other", "paths": []},
            ],
        })

        result = WPS.auto_add_to_category(
            self.config, "cat1", external, content_type_fn=self.content)
        self.assertEqual(result.status, "added")
        raw = read_json(categories_path)
        paths = raw["categories"][0]["paths"]
        self.assertEqual(paths, [existing, external])
        self.assertEqual(raw["extra"], "keep-me")
        self.assertEqual(raw["categories"][0]["color"], "red")
        self.assertEqual(raw["categories"][1], {"name": "other", "paths": []})

        # Exact same path -> exists, no duplicate.
        again = WPS.auto_add_to_category(
            self.config, "cat1", external, content_type_fn=self.content)
        self.assertEqual(again.status, "exists")
        self.assertEqual(len(read_json(categories_path)
                             ["categories"][0]["paths"]), 2)

        # Same filename + size + MD5 from another path -> reuse existing.
        duplicate = write_bytes(self.path("other/photo.png"),
                                read_bytes(external))
        dup = WPS.auto_add_to_category(
            self.config, "cat1", duplicate, content_type_fn=self.content)
        self.assertEqual(dup.status, "exists")
        self.assertEqual(dup.path, os.path.realpath(external))
        self.assertEqual(len(read_json(categories_path)
                             ["categories"][0]["paths"]), 2)

        # Same filename but different content -> keep both, never replace.
        different = write_bytes(self.path("other2/photo.png"),
                                TINY_PNG + b"different")
        diff = WPS.auto_add_to_category(
            self.config, "cat1", different, content_type_fn=self.content)
        self.assertEqual(diff.status, "added")
        paths = read_json(categories_path)["categories"][0]["paths"]
        self.assertEqual(len(paths), 3)
        self.assertIn(external, paths)
        self.assertIn(different, paths)
        self.assertEqual(read_bytes(existing), TINY_PNG)

        # A category directory covering the original -> already in pool.
        dir_pic = self.make_pic("catdir/inside.png")
        write_json(categories_path, {
            "version": 1,
            "categories": [{"name": "dir-cat",
                            "paths": [self.path("catdir")]}],
        })
        covered = WPS.auto_add_to_category(
            self.config, "dir-cat", dir_pic, content_type_fn=self.content)
        self.assertEqual(covered.status, "already_in_pool")
        self.assertEqual(
            read_json(categories_path)["categories"][0]["paths"],
            [self.path("catdir")])

        # Missing category fails without writing.
        missing = WPS.auto_add_to_category(
            self.config, "nope", external, content_type_fn=self.content)
        self.assertEqual(missing.status, "failed")

    def test_folder_auto_add_copy_suffix_and_dedupe(self):
        folder = self.path("walls")
        os.makedirs(folder)
        original = self.make_pic("outside/pic.png")
        result = WPS.auto_add_to_folder(
            folder, original, content_type_fn=self.content, size_limit=1024)
        self.assertEqual(result.status, "added")
        target = os.path.join(folder, "pic.png")
        self.assertTrue(os.path.isfile(target))
        self.assertFalse(os.path.islink(target))
        self.assertEqual(read_bytes(target), read_bytes(original))
        self.assertEqual(result.path, os.path.realpath(target))
        self.assertEqual(len(os.listdir(folder)), 1)

        # Exact duplicate content/name/size -> exists, no new file.
        again = WPS.auto_add_to_folder(
            folder, original, content_type_fn=self.content, size_limit=1024)
        self.assertEqual(again.status, "exists")
        self.assertEqual(again.path, os.path.realpath(target))
        self.assertEqual(len(os.listdir(folder)), 1)

        # Same name + same size but different MD5 -> suffix, never overwrite.
        same_size_diff = write_bytes(
            self.path("other2/pic.png"),
            TINY_PNG[:-1] + bytes([TINY_PNG[-1] ^ 0xFF]))
        self.assertEqual(len(read_bytes(same_size_diff)),
                         len(TINY_PNG))
        added = WPS.auto_add_to_folder(
            folder, same_size_diff, content_type_fn=self.content,
            size_limit=1024)
        self.assertEqual(added.status, "added")
        self.assertEqual(added.path,
                         os.path.realpath(os.path.join(folder, "pic (1).png")))
        self.assertEqual(read_bytes(target), TINY_PNG)
        self.assertEqual(
            read_bytes(os.path.join(folder, "pic (1).png")),
            read_bytes(same_size_diff))
        self.assertEqual(len(os.listdir(folder)), 2)

        # Re-adding the same conflicting file finds the suffixed copy and
        # does not create pic (2).png.
        repeat = WPS.auto_add_to_folder(
            folder, same_size_diff, content_type_fn=self.content,
            size_limit=1024)
        self.assertEqual(repeat.status, "exists")
        self.assertEqual(repeat.path,
                         os.path.realpath(os.path.join(folder, "pic (1).png")))
        self.assertEqual(len(os.listdir(folder)), 2)

        # Same name but different size also gets a suffix.
        diff_size = self.make_pic("other3/pic.png", TINY_PNG + b"more")
        third = WPS.auto_add_to_folder(
            folder, diff_size, content_type_fn=self.content, size_limit=1024)
        self.assertEqual(third.status, "added")
        self.assertTrue(os.path.isfile(os.path.join(folder, "pic (2).png")))
        self.assertEqual(len(os.listdir(folder)), 3)

        # File already inside the folder (direct or nested) is a no-op.
        before = sorted(os.listdir(folder))
        inside = self.make_pic("walls/already.png")
        res = WPS.auto_add_to_folder(
            folder, inside, content_type_fn=self.content, size_limit=1024)
        self.assertEqual(res.status, "already_in_pool")
        nested = self.make_pic("walls/sub/nested.png")
        res = WPS.auto_add_to_folder(
            folder, nested, content_type_fn=self.content, size_limit=1024)
        self.assertEqual(res.status, "already_in_pool")
        after = sorted(os.listdir(folder))
        self.assertEqual(after, sorted(before + ["already.png", "sub"]))

    def test_folder_auto_add_symlink_and_cache_protection(self):
        folder = self.path("walls")
        os.makedirs(folder)
        custom = self.path("custom-wallpapers")
        os.makedirs(custom)
        original = write_bytes(self.path("outside/big.png"),
                               TINY_PNG + b"A" * 3000)
        result = WPS.auto_add_to_folder(
            folder, original, content_type_fn=self.content, size_limit=1024)
        self.assertEqual(result.status, "added")
        target = os.path.join(folder, "big.png")
        self.assertTrue(os.path.islink(target))
        self.assertEqual(os.readlink(target), os.path.realpath(original))
        self.assertFalse(os.path.exists(
            os.path.join(folder, "copy-of-big")))
        self.assertTrue(os.path.isfile(original))
        again = WPS.auto_add_to_folder(
            folder, original, content_type_fn=self.content, size_limit=1024)
        self.assertEqual(again.status, "exists")
        self.assertEqual(again.path, os.path.realpath(original))
        self.assertEqual(len(os.listdir(folder)), 1)

        # Symlink source: link target is the resolved original, not the
        # intermediate symlink; link name comes from the user's symlink.
        real = write_bytes(self.path("outside/real.png"),
                           TINY_PNG + b"B" * 3000)
        link_source = os.path.join(self.path("outside"), "link.png")
        os.symlink(real, link_source)
        linked = WPS.auto_add_to_folder(
            folder, link_source, content_type_fn=self.content, size_limit=1024)
        self.assertEqual(linked.status, "added")
        link_target = os.path.join(folder, "link.png")
        self.assertTrue(os.path.islink(link_target))
        self.assertEqual(os.readlink(link_target), os.path.realpath(real))

        # A >= limit file already inside custom-wallpapers must never be
        # symlinked; it is skipped with a warning/result.
        lib_big = write_bytes(os.path.join(custom, "cache-big.png"),
                              TINY_PNG + b"C" * 3000)
        skipped = WPS.auto_add_to_folder(
            folder, lib_big, content_type_fn=self.content, size_limit=1024,
            custom_library_dirs=[custom])
        self.assertEqual(skipped.status, "skipped")
        self.assertFalse(os.path.lexists(os.path.join(folder, "cache-big.png")))

        # A < limit library file may be copied self-contained (never linked).
        lib_small = write_bytes(os.path.join(custom, "cache-small.png"),
                                TINY_PNG)
        copied = WPS.auto_add_to_folder(
            folder, lib_small, content_type_fn=self.content, size_limit=1024,
            custom_library_dirs=[custom])
        self.assertEqual(copied.status, "added")
        small_target = os.path.join(folder, "cache-small.png")
        self.assertTrue(os.path.isfile(small_target))
        self.assertFalse(os.path.islink(small_target))

    def test_folder_default_threshold_and_sparse_large_file(self):
        self.assertEqual(WPS.AUTO_ADD_SIZE_LIMIT_BYTES, 100 * 1024 * 1024)
        folder = self.path("walls-big")
        os.makedirs(folder)
        original = self.path("outside/sparse.png")
        os.makedirs(os.path.dirname(original), exist_ok=True)
        with open(original, "wb") as handle:
            handle.write(TINY_PNG)
            handle.truncate(WPS.AUTO_ADD_SIZE_LIMIT_BYTES)
        result = WPS.auto_add_to_folder(
            folder, original, content_type_fn=self.content)
        self.assertEqual(result.status, "added")
        target = os.path.join(folder, "sparse.png")
        self.assertTrue(os.path.islink(target))
        self.assertEqual(os.readlink(target), os.path.realpath(original))
        self.assertEqual(os.path.getsize(target),
                         WPS.AUTO_ADD_SIZE_LIMIT_BYTES)


# ---------------------------------------------------------------------------
# GSettings schema handling and CLI entry point
# ---------------------------------------------------------------------------

class SchemaAndMainTests(BaseCase):
    def test_gsettings_policy_source_missing_schema(self):
        class FakeSource:
            @staticmethod
            def get_default():
                return None

        class FakeGio:
            SettingsSchemaSource = FakeSource

        had_gio = "Gio" in WPS.__dict__
        had_glib = "GLib" in WPS.__dict__
        old_gio = WPS.__dict__.get("Gio")
        old_glib = WPS.__dict__.get("GLib")
        WPS.Gio = FakeGio
        WPS.GLib = object()

        def restore():
            if had_gio:
                WPS.Gio = old_gio
            else:
                WPS.__dict__.pop("Gio", None)
            if had_glib:
                WPS.GLib = old_glib
            else:
                WPS.__dict__.pop("GLib", None)

        self.addCleanup(restore)
        with self.assertRaises(WPS.SchemaUnavailableError) as ctx:
            WPS.GSettingsPolicySource()
        self.assertIn("not installed", str(ctx.exception))

    def test_gsettings_policy_source_missing_key(self):
        class FakeSchema:
            def get_key(self, name):
                return None

        class FakeLookup:
            @staticmethod
            def lookup(schema_id, recursive):
                return FakeSchema()

        class FakeSource:
            @staticmethod
            def get_default():
                return FakeLookup()

        class FakeGio:
            SettingsSchemaSource = FakeSource

        had_gio = "Gio" in WPS.__dict__
        had_glib = "GLib" in WPS.__dict__
        old_gio = WPS.__dict__.get("Gio")
        old_glib = WPS.__dict__.get("GLib")
        WPS.Gio = FakeGio
        WPS.GLib = object()

        def restore():
            if had_gio:
                WPS.Gio = old_gio
            else:
                WPS.__dict__.pop("Gio", None)
            if had_glib:
                WPS.GLib = old_glib
            else:
                WPS.__dict__.pop("GLib", None)

        self.addCleanup(restore)
        with self.assertRaises(WPS.SchemaUnavailableError) as ctx:
            WPS.GSettingsPolicySource()
        self.assertIn("has no key", str(ctx.exception))

    def test_create_policy_source_env_override(self):
        with unittest.mock.patch.dict(
                os.environ, {"GXDE_WALLPAPER_SLIDESHOW_POLICY": "login"}):
            source = WPS.create_policy_source()
        self.assertIsInstance(source, WPS.StaticPolicySource)
        self.assertEqual(source.get_policy(), "login")
        self.assertEqual(source.connect_changed(lambda _raw: None), 0)
        source.disconnect_changed(0)

    def test_main_exits_gracefully_when_schema_missing(self):
        stderr = io.StringIO()
        with unittest.mock.patch.object(
                WPS, "create_policy_source",
                side_effect=WPS.SchemaUnavailableError("schema missing")):
            with contextlib.redirect_stderr(stderr):
                rc = WPS.main(["--config-dir", self.tmp])
        self.assertEqual(rc, 1)
        self.assertIn("schema missing", stderr.getvalue())
        self.assertIn("exiting", stderr.getvalue())

    def test_create_policy_source_real_schema_read_only(self):
        # Reading the real policy value does not modify the user's dconf.
        try:
            source = WPS.GSettingsPolicySource()
        except WPS.SchemaUnavailableError:
            self.skipTest("com.deepin.dde.appearance GSettings schema missing")
        self.assertIsInstance(source.get_policy(), str)
        handler = source.connect_changed(lambda _raw: None)
        self.assertNotEqual(handler, 0)
        source.disconnect_changed(handler)


# ---------------------------------------------------------------------------
# End-to-end subprocess tests (dry-run + policy override + real main loop)
# ---------------------------------------------------------------------------

class SubprocessTests(BaseCase):
    def setUp(self):
        super().setUp()
        self.config = self.path("config")
        self.run_dir = self.path("run")
        self.pics = self.path("pics")
        self.other_pics = self.path("other-pics")
        self.sys = self.path("sys")
        self.custom = self.path("custom")
        for directory in [self.config, self.run_dir, self.pics,
                          self.other_pics, self.sys, self.custom]:
            os.makedirs(directory, exist_ok=True)
        self.a = self.make_pic("pics/a.png")
        self.b = self.make_pic("pics/b.png")
        self.o = self.make_pic("other-pics/o.png")

    def base_env(self, **overrides):
        env = dict(os.environ)
        env.update({
            "GXDE_WALLPAPER_SLIDESHOW_CONFIG_DIR": self.config,
            "GXDE_WALLPAPER_SLIDESHOW_RUNTIME_DIR": self.run_dir,
            "GXDE_WALLPAPER_SLIDESHOW_SYSTEM_DIRS": self.sys,
            "GXDE_WALLPAPER_SLIDESHOW_CUSTOM_WALLPAPERS_DIR": self.custom,
            "GXDE_WALLPAPER_SLIDESHOW_DRY_RUN": "1",
            "GXDE_WALLPAPER_SLIDESHOW_DEBOUNCE_MS": "50",
            "HOME": self.path("home"),
            "XDG_CONFIG_HOME": self.path("xdg"),
            "XDG_CACHE_HOME": self.path("xdg-cache"),
            "GXDE_WALLPAPER_SLIDESHOW_CACHE_DIR": self.path("cache"),
            "XDG_SESSION_ID": "subprocess-session",
            "GSETTINGS_BACKEND": "memory",
        })
        env.update(overrides)
        return env

    def start_plugin(self, env):
        return subprocess.Popen(
            [sys.executable, SCRIPT_PATH],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True)

    def stop_plugin(self, proc):
        if proc.poll() is None:
            proc.terminate()
        try:
            stdout, stderr = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            stdout, stderr = proc.communicate(timeout=5)
        return proc.returncode, stdout, stderr

    def wait_for_file(self, path, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if os.path.exists(path):
                return True
            time.sleep(0.05)
        return os.path.exists(path)

    def wait_for_dir(self, path, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if os.path.isdir(path):
                return True
            time.sleep(0.05)
        return os.path.isdir(path)

    def dynamic_wallpaper_paths(self):
        return [
            os.path.join(self.path("home"), ".config", "GXDE",
                         "dde-file-manager", "dynamicWallpaper"),
            os.path.join(self.path("xdg"), "GXDE", "dde-file-manager",
                         "dynamicWallpaper"),
        ]

    def wait_for_ready(self, timeout=8.0):
        """Wait until config/manual monitors are set up (startup complete)."""
        for target in self.dynamic_wallpaper_paths():
            parent = os.path.dirname(target)
            self.assertTrue(
                self.wait_for_dir(parent, timeout=timeout),
                "plugin did not create/watch %s" % parent)
        # _setup_config_monitor runs before _setup_manual_monitors; give the
        # initial policy apply a moment to finish before testing behavior.
        time.sleep(0.12)

    def test_version_and_help(self):
        version = subprocess.run(
            [sys.executable, SCRIPT_PATH, "--version"],
            capture_output=True, text=True, timeout=10)
        self.assertEqual(version.returncode, 0)
        self.assertIn("gxde-wallpaper-slideshow", version.stdout)
        help_result = subprocess.run(
            [sys.executable, SCRIPT_PATH, "--help"],
            capture_output=True, text=True, timeout=10)
        self.assertEqual(help_result.returncode, 0)
        self.assertIn("--dry-run", help_result.stdout)

    def test_executable_bit_set(self):
        self.assertTrue(os.access(SCRIPT_PATH, os.X_OK))

    def test_login_dry_run_subprocess(self):
        self.write_settings(self.config, "dir:" + self.pics, "sequential")
        env = self.base_env(GXDE_WALLPAPER_SLIDESHOW_POLICY="login")
        proc = self.start_plugin(env)
        try:
            self.wait_for_ready()
            state_path = os.path.join(self.config, "slideshow-state.json")
            marker_path = os.path.join(
                self.run_dir, "gxde-daemon-wallpaper-slideshow-login")
            self.assertTrue(self.wait_for_file(state_path, timeout=8))
            self.assertTrue(self.wait_for_file(marker_path, timeout=8))
            pump_for(0.3)
        finally:
            rc, _stdout, stderr = self.stop_plugin(proc)
        self.assertEqual(rc, 0, stderr)
        state = read_json(state_path)
        self.assertEqual(state["source"], "dir:" + self.pics)
        self.assertEqual(state["order"], "sequential")
        self.assertEqual(state["last_file"], os.path.realpath(self.a))
        self.assertEqual(state["showed"], [os.path.realpath(self.a)])
        with open(marker_path, "r", encoding="utf-8") as handle:
            self.assertEqual(handle.read().strip(), "subprocess-session")
        self.assertIn("Selected wallpaper", stderr)
        self.assertIn("source=dir:" + self.pics, stderr)
        self.assertIn("order=sequential", stderr)
        self.assertIn("type=image", stderr)
        self.assertIn("DRY_RUN", stderr)
        self.assertIn("Login marker updated", stderr)
        # Real user configuration was not touched: HOME and XDG_CONFIG_HOME
        # are both temp dirs; only the empty dde-file-manager directories
        # watched for manual dynamic-wallpaper changes may be created.
        for gxde_dir in (
                os.path.join(self.path("home"), ".config", "GXDE"),
                os.path.join(self.path("xdg"), "GXDE")):
            self.assertTrue(os.path.isdir(
                os.path.join(gxde_dir, "dde-file-manager")), gxde_dir)
            self.assertFalse(os.path.exists(
                os.path.join(gxde_dir, "gxde-wallpaper-chooser")))
            self.assertEqual(
                [name for _root, _dirs, files in os.walk(gxde_dir)
                 for name in files], [], gxde_dir)
        # No timer switch happened for login policy.
        self.assertEqual(state["showed"], [os.path.realpath(self.a)])

    def test_numeric_policy_subprocess_waits_then_repeats(self):
        self.write_settings(self.config, "dir:" + self.pics, "sequential")
        env = self.base_env(GXDE_WALLPAPER_SLIDESHOW_POLICY="1")
        proc = self.start_plugin(env)
        state_path = os.path.join(self.config, "slideshow-state.json")
        try:
            self.wait_for_ready()
            self.assertFalse(os.path.exists(state_path),
                             "first switch must wait for the interval")
            self.assertTrue(self.wait_for_file(state_path, timeout=8))
            # Wait for the second tick (sequential picks b next).
            def second_tick():
                try:
                    return read_json(state_path).get("last_file") \
                        == os.path.realpath(self.b)
                except (OSError, ValueError):
                    return False

            deadline = time.monotonic() + 4
            while time.monotonic() < deadline and not second_tick():
                time.sleep(0.05)
            self.assertTrue(second_tick())
        finally:
            rc, _stdout, stderr = self.stop_plugin(proc)
        self.assertEqual(rc, 0, stderr)
        state = read_json(state_path)
        self.assertEqual(state["last_file"], os.path.realpath(self.b))
        self.assertEqual(state["showed"],
                         [os.path.realpath(self.a), os.path.realpath(self.b)])
        self.assertIn("Timer armed: first switch in 1 seconds", stderr)
        self.assertIn("DRY_RUN", stderr)

    def test_config_hot_reload_subprocess(self):
        self.write_settings(self.config, "dir:" + self.pics, "sequential")
        env = self.base_env(GXDE_WALLPAPER_SLIDESHOW_POLICY="60")
        proc = self.start_plugin(env)
        state_path = os.path.join(self.config, "slideshow-state.json")
        try:
            self.wait_for_ready()
            # No timer switch expected under the 60s policy.
            self.assertFalse(os.path.exists(state_path))
            self.write_settings(self.config, "dir:" + self.other_pics,
                                "reverse")
            self.assertTrue(self.wait_for_file(state_path, timeout=8))
            state = read_json(state_path)
            self.assertEqual(state["source"], "dir:" + self.other_pics)
            self.assertEqual(state["order"], "reverse")
            self.assertEqual(state["last_file"], "")
            self.assertEqual(state["showed"], [])
        finally:
            rc, _stdout, stderr = self.stop_plugin(proc)
        self.assertEqual(rc, 0, stderr)
        self.assertIn("Slideshow settings changed", stderr)

    def test_sigterm_clean_exit(self):
        self.write_settings(self.config, "dir:" + self.pics, "sequential")
        env = self.base_env(GXDE_WALLPAPER_SLIDESHOW_POLICY="60")
        proc = self.start_plugin(env)
        try:
            self.wait_for_ready()
        finally:
            rc, _stdout, stderr = self.stop_plugin(proc)
        self.assertEqual(rc, 0, stderr)
        self.assertIn("Received signal 15", stderr)
        self.assertIn("wallpaper-slideshow stopped", stderr)

    def test_manual_dynamic_wallpaper_file_subprocess(self):
        require_ffmpeg()
        vids = self.path("vids")
        os.makedirs(vids, exist_ok=True)
        clip = make_video(os.path.join(vids, "clip.mp4"))
        self.write_settings(self.config, "dir:" + vids, "sequential")
        env = self.base_env(GXDE_WALLPAPER_SLIDESHOW_POLICY="60")
        proc = self.start_plugin(env)
        state_path = os.path.join(self.config, "slideshow-state.json")
        # Panel/chooser/FileUtils write $HOME/.config even when
        # XDG_CONFIG_HOME is redirected; HOME and XDG are distinct temp dirs.
        home_dynamic_path, xdg_dynamic_path = self.dynamic_wallpaper_paths()
        self.assertNotEqual(home_dynamic_path, xdg_dynamic_path)
        try:
            self.wait_for_ready()
            # No timer switch should happen under the 60s policy.
            self.assertFalse(os.path.exists(state_path))
            write_text(home_dynamic_path, clip)

            def manual_detected():
                try:
                    return (read_json(state_path).get("last_file")
                            == os.path.realpath(clip))
                except (OSError, ValueError):
                    return False

            deadline = time.monotonic() + 8
            while time.monotonic() < deadline and not manual_detected():
                time.sleep(0.05)
            self.assertTrue(manual_detected())
        finally:
            rc, _stdout, stderr = self.stop_plugin(proc)
        self.assertEqual(rc, 0, stderr)
        state = read_json(state_path)
        self.assertEqual(state["last_file"], os.path.realpath(clip))
        self.assertIn("External manual wallpaper change detected", stderr)
        self.assertIn("Manual wallpaper is in the current pool", stderr)

    def test_gsettings_policy_change_with_memory_backend(self):
        """Exercise the real GSettingsPolicySource + changed signal.

        GSETTINGS_BACKEND=memory keeps the user's real dconf untouched; both
        the plugin's policy source and this test's writer share the in-memory
        backend inside the subprocess.
        """
        code = r'''
import base64, importlib.machinery, importlib.util, json, os, random, sys, tempfile, time
path = sys.argv[1]
loader = importlib.machinery.SourceFileLoader("wps_gsettings_test", path)
spec = importlib.util.spec_from_loader(loader.name, loader)
module = importlib.util.module_from_spec(spec)
sys.modules[loader.name] = module
loader.exec_module(module)
Gio, GLib = module._ensure_gi()
source = Gio.SettingsSchemaSource.get_default()
schema = source.lookup(module.SCHEMA_ID, True) if source is not None else None
if schema is None or schema.get_key("wallpaper-slideshow") is None:
    print("SCHEMA_MISSING")
    sys.exit(77)
settings = Gio.Settings.new_full(schema, None, None)
settings.set_string("wallpaper-slideshow", "")
policy_source = module.GSettingsPolicySource()
tmp = tempfile.mkdtemp(prefix="wps-gsettings-")
config = os.path.join(tmp, "config"); pics = os.path.join(tmp, "pics")
os.makedirs(config); os.makedirs(pics)
png = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAIAAAD8GO2jAAAACXBIWXMAAAABAAAAAQBPJcTW"
    "AAAAKUlEQVR4nO3NsQ0AAAzCMP6/uUOfgM1S5jiXTNveAQAAAAAAAAAAQLEHYnzwLj35"
    "vHUAAAAASUVORK5CYII=")
open(os.path.join(pics, "a.png"), "wb").write(png)
with open(os.path.join(config, "slideshow.json"), "w") as handle:
    json.dump({"version": 1, "source": "dir:" + pics, "order": "sequential"}, handle)
class Switcher:
    def __init__(self): self.switches = []
    def switch(self, media, callback):
        self.switches.append(media)
        callback(True, "fake")
    def cancel_pending(self): pass
switcher = Switcher()
engine = module.SlideshowEngine(config, system_dirs=[], custom_dir=os.path.join(tmp, "custom"), rng=random.Random(1))
daemon = module.SlideshowDaemon(
    engine, policy_source, switcher=switcher,
    runtime_dir=os.path.join(tmp, "run"), debounce_ms=30,
    fallback_default_paths=[], fallback_builtin_dirs=[],
    black_cache_dir=os.path.join(tmp, "cache"),
    dynamic_wallpaper_path=os.path.join(tmp, "dynamicWallpaper"),
    manual_suppress_seconds=0.0)
daemon.start()
assert daemon._timer_id == 0, "empty policy must be off"
assert switcher.switches == []
settings.set_string("wallpaper-slideshow", "1")
ctx = GLib.MainContext.default()
deadline = time.monotonic() + 4.0
while time.monotonic() < deadline and not switcher.switches:
    while ctx.pending(): ctx.iteration(False)
    time.sleep(0.01)
if not switcher.switches:
    print("no switch after policy change")
    daemon.stop()
    sys.exit(2)
assert switcher.switches[0].kind == "image"
assert daemon._timer_id != 0
# Switching to login at runtime arms no timer and does not switch immediately.
settings.set_string("wallpaper-slideshow", "login")
count = len(switcher.switches)
time.sleep(0.3)
while ctx.pending(): ctx.iteration(False)
assert daemon._timer_id == 0
assert len(switcher.switches) == count
settings.set_string("wallpaper-slideshow", "")
daemon.stop()
print("GSETTINGS_OK")
'''
        env = dict(os.environ)
        env.pop("GXDE_WALLPAPER_SLIDESHOW_POLICY", None)
        env["GSETTINGS_BACKEND"] = "memory"
        env["GXDE_WALLPAPER_SLIDESHOW_DEBUG"] = "0"
        result = subprocess.run(
            [sys.executable, "-c", code, SCRIPT_PATH],
            env=env, capture_output=True, text=True, timeout=20)
        if result.returncode == 77:
            self.skipTest("com.deepin.dde.appearance schema missing")
        self.assertEqual(result.returncode, 0,
                         "stdout=%r stderr=%r" % (result.stdout,
                                                  result.stderr))
        self.assertIn("GSETTINGS_OK", result.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
