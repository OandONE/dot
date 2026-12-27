import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE_ROOT = os.path.join(PROJECT_ROOT, "dot")
if SOURCE_ROOT not in sys.path:
    sys.path.insert(0, SOURCE_ROOT)

from core.watcher import Watcher


def pipewire_object(object_id, object_type, props=None, **info_fields):
    info = {"props": props or {}}
    info.update(info_fields)
    return {"id": object_id, "type": f"PipeWire:Interface:{object_type}", "info": info}


class PipeWireVideoClassificationTests(unittest.TestCase):
    def setUp(self):
        self.watcher = Watcher.__new__(Watcher)
        self.watcher.desktop_backend = Mock()
        self.watcher._is_foreground = Mock(return_value=False)

    @patch("core.watcher.psutil.Process")
    def test_camera_stream_input_is_not_misclassified_as_screenshare(self, process_factory):
        process_factory.return_value.name.return_value = "snapshot"
        payload = [
            pipewire_object(40, "Client", {
                "application.name": "snapshot",
                "application.process.id": "143539",
            }),
            pipewire_object(60, "Node", {
                "media.class": "Video/Source",
                "media.role": "Camera",
                "api.v4l2.path": "/dev/video0",
            }),
            pipewire_object(70, "Node", {
                "media.class": "Stream/Input/Video",
                "node.name": "org.gnome.Snapshot",
                "client.id": 40,
            }),
            pipewire_object(
                71, "Link", {},
                **{
                    "output-node-id": 60,
                    "input-node-id": 70,
                    "state": "active",
                },
            ),
        ]

        camera = self.watcher._linked_video_consumers(payload, "Camera")
        screenshare = self.watcher._linked_video_consumers(payload, "Screen")
        screenshare_role_streams = self.watcher._pipewire_stream_processes(
            {"Stream/Input/Video", "Stream/Output/Video"},
            media_roles={"Screen"},
            snapshot=payload,
        )

        self.assertEqual(camera[0]["pid"], "143539")
        self.assertEqual(camera[0]["name"], "snapshot")
        self.assertEqual(screenshare, [])
        self.assertEqual(screenshare_role_streams, [])

    @patch("core.watcher.psutil.Process")
    def test_screen_role_stream_is_detected_as_screenshare(self, process_factory):
        process_factory.return_value.name.return_value = "zoom"
        payload = [
            pipewire_object(73, "Client", {
                "application.name": "Zoom",
                "application.process.id": "4321",
            }),
            pipewire_object(74, "Node", {
                "media.class": "Stream/Input/Video",
                "media.role": "Screen",
                "media.name": "Zoom wayland screencast",
                "client.id": 73,
            }),
        ]

        result = self.watcher._pipewire_stream_processes(
            {"Stream/Input/Video", "Stream/Output/Video"},
            media_roles={"Screen"},
            snapshot=payload,
        )
        self.assertEqual(result[0]["pid"], "4321")
        self.assertEqual(result[0]["name"], "zoom")

    @patch("core.watcher.psutil.Process")
    def test_legacy_pw_dump_fixture_without_type_fields_still_parses(self, process_factory):
        process_factory.return_value.name.return_value = "sample-app"
        payload = [
            {"id": 10, "info": {"props": {
                "media.class": "Stream/Input/Audio", "client.id": 20,
            }}},
            {"id": 20, "info": {"props": {
                "application.name": "Sample App", "application.process.id": "321",
            }}},
        ]
        result = self.watcher._pipewire_stream_processes(
            {"Stream/Input/Audio"}, snapshot=payload
        )
        self.assertEqual(result, [{
            "pid": "321", "name": "sample-app", "foreground": False,
        }])

    @patch("core.watcher.psutil.Process")
    def test_camera_source_can_be_linked_to_consumer_stream(self, process_factory):
        process_factory.return_value.name.return_value = "cheese"
        payload = [
            pipewire_object(20, "Client", {
                "application.name": "Cheese",
                "application.process.id": "9876",
            }),
            pipewire_object(10, "Node", {
                "media.class": "Video/Source",
                "api.v4l2.path": "/dev/video2",
            }),
            pipewire_object(30, "Node", {
                "media.class": "Stream/Input/Video",
                "client.id": 20,
            }),
            pipewire_object(
                40, "Link", {},
                **{
                    "output-node-id": 10,
                    "input-node-id": 30,
                    "state": "active",
                },
            ),
        ]

        result = self.watcher._linked_video_consumers(payload, "Camera")
        self.assertEqual(result[0]["pid"], "9876")

    def test_linked_video_source_without_any_client_is_safe(self):
        payload = [
            pipewire_object(10, "Node", {
                "media.class": "Video/Source",
                "api.v4l2.path": "/dev/video2",
            }),
        ]

        self.assertEqual(
            self.watcher._linked_video_consumers(payload, "Camera"),
            [],
        )

    def test_stop_event_keeps_original_process_name_for_history_and_notification(self):
        from datetime import datetime, timedelta

        self.watcher.active_devices = {"camera": None}
        self.watcher.process_names = {"camera": {"1234": "snapshot"}}
        self.watcher.notifier = Mock()
        self.watcher.logger = Mock()
        previous_pids = {"1234"}
        start_times = {"1234": datetime.now() - timedelta(seconds=3)}

        self.watcher._process_device_changes(
            "camera", set(), previous_pids, start_times
        )

        self.watcher.logger.log_access.assert_called_once()
        args = self.watcher.logger.log_access.call_args.args
        self.assertEqual(args[:3], ("camera", "snapshot", "1234"))
        self.assertGreater(args[3], 0)
        self.watcher.notifier.notify.assert_called_once_with(
            "camera", "snapshot", "stopped"
        )
        self.assertEqual(self.watcher.process_names["camera"], {})


if __name__ == "__main__":
    unittest.main()
