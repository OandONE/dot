"""Device activity watcher backed by PipeWire and Linux V4L2 process data

Camera and screen-capture streams are classified from PipeWire's media.role
and graph links. In particular, Stream/Input/Video alone is NOT evidence of
screen sharing: it is also used by camera consumers
"""

import glob
import json
import re
import subprocess
from datetime import datetime

import psutil

from core.logger import Logger
from core.notifier import Notifier
from desktop import get_desktop_backend


_PIPEWIRE_SERVICES = {"pipewire", "wireplumber", "pulseaudio"}
_VIDEO_STREAM_CLASSES = {"Stream/Input/Video", "Stream/Output/Video"}


class Watcher:
    def __init__(self, config, desktop_backend=None):
        self.config = config
        self.desktop_backend = (
            desktop_backend if desktop_backend is not None else get_desktop_backend()
        )
        self.active_devices = {}
        self.logger = Logger()
        self.notifier = Notifier()

        self.previous_mic_pids = set()
        self.previous_cam_pids = set()
        self.previous_scr_pids = set()
        self.mic_start_time = {}
        self.cam_start_time = {}
        self.scr_start_time = {}

        # Keep the application name paired with each PID so stop events can be
        # logged and notified with the same name as the corresponding start
        self.process_names = {
            "microphone": {},
            "camera": {},
            "screenshare": {},
        }

    def check_all(self, notify=True):
        from core.config import load_config

        self.config = load_config()
        devices = self.config.get("devices", {})
        monitor_anything = any(
            devices.get(key, False)
            for key in ("microphone", "camera", "screenshare")
        )

        snapshot = None
        snapshot_error = None
        if monitor_anything:
            try:
                snapshot = self._read_pipewire_dump()
            except (
                subprocess.SubprocessError,
                json.JSONDecodeError,
                OSError,
                ValueError,
                TypeError,
            ) as exc:
                snapshot_error = exc

        if devices.get("microphone", False):
            self.check_microphone(notify=notify, snapshot=snapshot, snapshot_error=snapshot_error)
        else:
            self._reset_device_tracking(
                "microphone", self.previous_mic_pids, self.mic_start_time
            )

        if devices.get("camera", False):
            self.check_camera(notify=notify, snapshot=snapshot, snapshot_error=snapshot_error)
        else:
            self._reset_device_tracking(
                "camera", self.previous_cam_pids, self.cam_start_time
            )

        if devices.get("screenshare", False):
            self.check_screenshare(notify=notify, snapshot=snapshot, snapshot_error=snapshot_error)
        else:
            self._reset_device_tracking(
                "screenshare", self.previous_scr_pids, self.scr_start_time
            )

        return True

    def _reset_device_tracking(self, device, previous_pids, start_times):
        """Forget an observation interval without fabricating a stop event"""
        previous_pids.clear()
        start_times.clear()
        if not hasattr(self, "process_names"):
            self.process_names = {}
        self.process_names.setdefault(device, {}).clear()
        self.active_devices[device] = None

    @staticmethod
    def _props(item):
        info = item.get("info") if isinstance(item, dict) else None
        props = info.get("props", {}) if isinstance(info, dict) else {}
        return props if isinstance(props, dict) else {}

    @staticmethod
    def _object_type(item):
        if not isinstance(item, dict):
            return ""
        return str(item.get("type", "")).rsplit(":", 1)[-1]

    def _read_pipewire_dump(self):
        result = subprocess.run(
            ["pw-dump"], capture_output=True, text=True, timeout=3, check=False
        )
        if result.returncode != 0:
            raise subprocess.CalledProcessError(
                result.returncode,
                result.args,
                output=result.stdout,
                stderr=result.stderr,
            )
        data = json.loads(result.stdout)
        if not isinstance(data, list):
            raise ValueError("pw-dump returned an unexpected JSON structure")
        return data

    def check_microphone(self, notify=True, snapshot=None, snapshot_error=None):
        try:
            if snapshot_error is not None:
                raise snapshot_error
            processes = self._pipewire_stream_processes(
                {"Stream/Input/Audio"}, snapshot=snapshot
            )
            self._update_device(
                "microphone", processes, notify,
                self.previous_mic_pids, self.mic_start_time,
            )
        except (
            subprocess.SubprocessError,
            json.JSONDecodeError,
            OSError,
            ValueError,
            TypeError,
            psutil.Error,
        ) as exc:
            print(f"[MIC] Error: {exc}")
            self.active_devices["microphone"] = None

    def check_camera(self, notify=True, snapshot=None, snapshot_error=None):
        """Detect applications consuming a PipeWire camera source.

        On Ubuntu/GNOME, PipeWire commonly owns /dev/video0 while the actual
        application is represented by a Stream/Input/Video node. We therefore
        follow active PipeWire links from Video/Source (media.role=Camera or a
        V4L2 device path) to the consuming stream and resolve its client PID.
        Direct V4L2 users are retained as a fallback via fuser.
        """
        processes = []
        try:
            if snapshot_error is not None:
                raise snapshot_error
            data = snapshot if snapshot is not None else self._read_pipewire_dump()
            processes.extend(self._linked_video_consumers(data, source_role="Camera"))
        except (
            subprocess.SubprocessError,
            json.JSONDecodeError,
            OSError,
            ValueError,
            TypeError,
        ) as exc:
            print(f"[CAM] PipeWire detection error: {exc}")

        # Also support applications opening V4L2 devices directly (without
        # PipeWire). Service processes are deliberately excluded here because
        # they do not identify the application using the camera
        try:
            processes.extend(self._direct_v4l2_processes())
        except (subprocess.SubprocessError, OSError, psutil.Error) as exc:
            print(f"[CAM] V4L2 process fallback error: {exc}")

        unique_processes = self._unique_processes(processes)
        self._update_device(
            "camera", unique_processes, notify,
            self.previous_cam_pids, self.cam_start_time,
        )

    def check_screenshare(self, notify=True, snapshot=None, snapshot_error=None):
        """Detect actual screen-capture streams, not all video-input streams

        PipeWire uses Stream/Input/Video for both camera capture and screencast
        The media.role=Screen property or a link from a Video/Source node with
        media.role=Screen is the distinguishing information
        """
        try:
            if snapshot_error is not None:
                raise snapshot_error
            data = snapshot if snapshot is not None else self._read_pipewire_dump()
            processes = self._linked_video_consumers(data, source_role="Screen")
            processes.extend(
                self._pipewire_stream_processes(
                    _VIDEO_STREAM_CLASSES,
                    media_roles={"Screen"},
                    snapshot=data,
                )
            )
            self._update_device(
                "screenshare", self._unique_processes(processes), notify,
                self.previous_scr_pids, self.scr_start_time,
            )
        except (
            subprocess.SubprocessError,
            json.JSONDecodeError,
            OSError,
            ValueError,
            TypeError,
            psutil.Error,
        ) as exc:
            print(f"[SCREENSHARE] Error: {exc}")
            self.active_devices["screenshare"] = None

    def _client_process(self, client_id, clients_by_id):
        client = clients_by_id.get(str(client_id))
        if not client:
            return None
        client_props = self._props(client)
        app_pid = client_props.get("application.process.id")
        if app_pid is None:
            return None
        try:
            pid = int(app_pid)
            if pid <= 1:
                return None
            proc = psutil.Process(pid)
            # Keep the OS process name as the canonical process label, as in
            # the previous implementation; application.name is a fallback
            process_name = proc.name() or client_props.get("application.name") or "unknown"
            return {
                "pid": str(pid),
                "name": process_name,
                "foreground": self._is_foreground(pid),
            }
        except (TypeError, ValueError, psutil.Error):
            # Clients can exit between pw-dump and process inspection
            return None

    def _linked_video_consumers(self, data, source_role):
        """Return client processes linked to a Video/Source of source_role"""
        nodes_by_id = {}
        clients_by_id = {}
        for item in data:
            if not isinstance(item, dict) or item.get("id") is None:
                continue
            object_type = self._object_type(item)
            props = self._props(item)
            if object_type == "Node" or (not object_type and "media.class" in props):
                nodes_by_id[str(item["id"])] = item
            if object_type == "Client" or (
                not object_type and "application.process.id" in props
            ):
                clients_by_id[str(item["id"])] = item

                source_ids = set()
        target_role = source_role.casefold()

        for node_id, node in nodes_by_id.items():
            props = self._props(node)

            media_class = props.get("media.class")
            role = str(props.get("media.role", "")).casefold()
            v4l2_path = str(
                props.get("api.v4l2.path", props.get("object.path", ""))
            )

            node_name = str(props.get("node.name", "")).casefold()
            media_name = str(props.get("media.name", "")).casefold()

            is_source = media_class == "Video/Source"

            # Standard PipeWire camera/screen source
            if is_source and role == target_role:
                source_ids.add(node_id)

            # Camera fallback for V4L2 devices without media.role
            elif (
                target_role == "camera"
                and is_source
                and v4l2_path.startswith("/dev/video")
            ):
                source_ids.add(node_id)

            # GNOME screen sharing appears as:
            # Stream/Output/Video -> Stream/Input/Video
            # instead of Video/Source with media.role=Screen
            elif (
                target_role == "screen"
                and media_class == "Stream/Output/Video"
                and node_name == "gnome-shell"
                and media_name == "meta-screen-cast-src"
            ):
                source_ids.add(node_id)

        # A stream can advertise its role directly even if the source node is
        # not visible in this client's PipeWire graph
        processes = []
        for node in nodes_by_id.values():
            props = self._props(node)
            if (
                props.get("media.class") in _VIDEO_STREAM_CLASSES
                and str(props.get("media.role", "")).casefold() == target_role
            ):
                process = self._client_process(props.get("client.id"), clients_by_id)
                if process:
                    processes.append(process)

        if not source_ids:
            return self._unique_processes(processes)

        linked_pairs = set()
        for item in data:
            if self._object_type(item) != "Link":
                continue
            info = item.get("info") if isinstance(item.get("info"), dict) else {}
            props = info.get("props", {}) if isinstance(info, dict) else {}
            if not isinstance(props, dict):
                props = {}
            output_id = info.get("output-node-id", props.get("link.output.node"))
            input_id = info.get("input-node-id", props.get("link.input.node"))
            if output_id is None or input_id is None:
                continue
            state = str(info.get("state", "")).casefold()
            if state and state not in {"active", "paused"}:
                continue
            linked_pairs.add((str(output_id), str(input_id)))

        for output_id, input_id in linked_pairs:
            # Standard PipeWire media graph direction is source -> consumer
            if output_id in source_ids:
                candidate_id = input_id
            elif input_id in source_ids:
                # Be tolerant of backends that expose reversed endpoint data
                candidate_id = output_id
            else:
                continue

            candidate = nodes_by_id.get(candidate_id)
            if not candidate:
                continue
            candidate_props = self._props(candidate)
            if candidate_props.get("media.class") != "Stream/Input/Video":
                continue
            process = self._client_process(candidate_props.get("client.id"), clients_by_id)
            if process:
                processes.append(process)

        return self._unique_processes(processes)

    def _pipewire_stream_processes(self, media_classes, media_roles=None, snapshot=None):
        """Map matching PipeWire streams to their owning client processes."""
        data = snapshot if snapshot is not None else self._read_pipewire_dump()
        if not isinstance(data, list):
            raise ValueError("pw-dump returned an unexpected JSON structure")

        clients_by_id = {}
        for item in data:
            if not isinstance(item, dict) or item.get("id") is None:
                continue
            props = self._props(item)
            if self._object_type(item) == "Client" or (
                not self._object_type(item) and "application.process.id" in props
            ):
                clients_by_id[str(item["id"])] = item

        wanted_roles = (
            {str(role).casefold() for role in media_roles}
            if media_roles is not None else None
        )
        processes = []
        for stream in data:
            if not isinstance(stream, dict):
                continue
            props = self._props(stream)
            if self._object_type(stream) not in {"", "Node"}:
                continue
            if props.get("media.class") not in media_classes:
                continue
            if wanted_roles is not None:
                role = str(props.get("media.role", "")).casefold()
                if role not in wanted_roles:
                    continue
            process = self._client_process(props.get("client.id"), clients_by_id)
            if process:
                processes.append(process)
        return self._unique_processes(processes)

    def _direct_v4l2_processes(self):
        """Find direct V4L2 users while avoiding false PIDs from device names."""
        processes = []
        device_paths = sorted(glob.glob("/dev/video*"))
        for device_path in device_paths:
            result = subprocess.run(
                ["fuser", device_path],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            output = f"{result.stdout}\n{result.stderr}"
            # fuser normally prefixes output with '/dev/videoN:'. Parse only
            # the text following that delimiter so the N in videoN is not
            # accidentally interpreted as a PID
            if ":" in output:
                output = output.split(":", 1)[1]
            for pid_text in re.findall(r"\b(\d+)\b", output):
                pid = int(pid_text)
                if pid <= 1:
                    continue
                try:
                    proc = psutil.Process(pid)
                    name = proc.name()
                    if name.casefold() in _PIPEWIRE_SERVICES:
                        continue
                    processes.append({
                        "pid": str(pid),
                        "name": name or "unknown",
                        "foreground": self._is_foreground(pid),
                    })
                except (ValueError, psutil.Error):
                    continue
        return self._unique_processes(processes)

    def _update_device(self, device, processes, notify, previous_pids, start_times):
        unique_processes = self._unique_processes(processes)
        self.active_devices[device] = unique_processes or None
        current_pids = {process["pid"] for process in unique_processes}
        if notify:
            self._process_device_changes(
                device=device,
                current_pids=current_pids,
                previous_pids=previous_pids,
                start_times=start_times,
            )
        previous_pids.clear()
        previous_pids.update(current_pids)

    def _process_device_changes(self, device, current_pids, previous_pids, start_times):
        if not hasattr(self, "process_names"):
            self.process_names = {}
        process_names = self.process_names.setdefault(device, {})
        started_pids = current_pids - previous_pids
        stopped_pids = previous_pids - current_pids
        processes = self.active_devices.get(device) or []
        process_by_pid = {process["pid"]: process for process in processes}

        for pid in started_pids:
            process = process_by_pid.get(pid, {})
            process_name = process.get("name", "unknown")
            start_times[pid] = datetime.now()
            process_names[pid] = process_name
            self.notifier.notify(device, process_name, "started")
            self.logger.log_access(device, process_name, pid)

        for pid in stopped_pids:
            process_name = process_names.pop(pid, "unknown")
            start = start_times.pop(pid, None)
            if start is not None:
                duration = max(0, int((datetime.now() - start).total_seconds()))
                if duration > 0:
                    self.logger.log_access(device, process_name, pid, duration)
            self.notifier.notify(device, process_name, "stopped")

    @staticmethod
    def _unique_processes(processes):
        seen = set()
        result = []
        for process in processes:
            pid = str(process["pid"])
            if pid in seen:
                continue
            seen.add(pid)
            normalized = dict(process)
            normalized["pid"] = pid
            result.append(normalized)
        return result

    def _is_foreground(self, pid):
        """Delegate foreground-window detection to the active desktop backend"""
        try:
            return bool(self.desktop_backend.is_foreground_process(int(pid)))
        except Exception:
            return False

    def get_status(self):
        all_processes = []
        for processes in self.active_devices.values():
            if processes:
                all_processes.extend(processes)
        if not all_processes:
            return "idle", None
        unique_pids = {process["pid"] for process in all_processes}
        if len(unique_pids) > 1:
            return "multiple", all_processes
        return "active", all_processes
