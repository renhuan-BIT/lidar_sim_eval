import argparse
import csv
import errno
import json
import math
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse


WORKSPACE_ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = Path(__file__).resolve().parent
STATIC_ROOT = APP_ROOT / "static"
LOG_ROOT = APP_ROOT / "workbench_logs"
DATA_LINK_RESULT_ROOT = WORKSPACE_ROOT / "results" / "data_link_timestamp"
RANGE_ACCURACY_RESULT_ROOT = WORKSPACE_ROOT / "results" / "range_accuracy"
NEAR_BLIND_ZONE_RESULT_ROOT = WORKSPACE_ROOT / "results" / "near_blind_zone"
ANGLE_ACCURACY_RESULT_ROOT = WORKSPACE_ROOT / "results" / "angle_accuracy"
LIGHT_ROBUSTNESS_RESULT_ROOT = WORKSPACE_ROOT / "results" / "light_robustness"
MATERIAL_RESPONSE_RESULT_ROOT = WORKSPACE_ROOT / "results" / "material_response"
INCIDENCE_ANGLE_RESULT_ROOT = WORKSPACE_ROOT / "results" / "incidence_angle"
DESKEW_REPLAY_RESULT_ROOT = WORKSPACE_ROOT / "results" / "imu_motion_deskew_V3"
RESULT_ROOT = DATA_LINK_RESULT_ROOT

PROCESSES = {}
MANAGED_PROCESS_NAMES = (
    "data_link_check",
    "range_accuracy",
    "near_blind_zone",
    "angle_accuracy",
    "light_robustness",
    "material_response",
    "incidence_angle",
    "motion_distortion_deskew",
)
SCAN_STREAM = {
    "topic": None,
    "process": None,
    "thread": None,
    "sample": None,
    "updated_at": None,
    "last_error": None,
}
SCAN_STREAM_LOCK = threading.Lock()


class WorkbenchServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def ros_prefix():
    commands = []
    ros_setup = Path("/opt/ros/humble/setup.bash")
    workspace_setup = WORKSPACE_ROOT / "install" / "setup.bash"

    if ros_setup.exists():
        commands.append(f"source {shlex.quote(str(ros_setup))}")
    if workspace_setup.exists():
        commands.append(f"source {shlex.quote(str(workspace_setup))}")

    return " && ".join(commands)


def bash_command(command):
    prefix = ros_prefix()
    if prefix:
        return f"{prefix} && {command}"
    return command


def run_shell(command, timeout=8):
    completed = subprocess.run(
        ["bash", "-lc", bash_command(command)],
        cwd=str(WORKSPACE_ROOT),
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
    )
    return {
        "returncode": completed.returncode,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
    }


def parse_float(value):
    text = value.strip().strip("'\"")
    if text in (".inf", "inf", "+.inf", "+inf"):
        return math.inf
    if text in ("-.inf", "-inf"):
        return -math.inf
    if text in (".nan", "nan"):
        return math.nan
    return float(text)


def read_json_body(handler):
    length = int(handler.headers.get("Content-Length", "0"))
    if length <= 0:
        return {}
    raw = handler.rfile.read(length)
    if not raw:
        return {}
    return json.loads(raw.decode("utf-8"))


def process_alive(name):
    entry = PROCESSES.get(name)
    return entry is not None and entry["process"].poll() is None


def process_info(name):
    entry = PROCESSES.get(name)
    if entry is None:
        return {
            "running": False,
            "pid": None,
            "command": None,
            "started_at": None,
            "log_path": None,
        }

    process = entry["process"]
    return {
        "running": process.poll() is None,
        "pid": process.pid,
        "returncode": process.poll(),
        "command": entry["command"],
        "started_at": entry["started_at"],
        "log_path": str(entry["log_path"]),
    }


def stop_process(name):
    entry = PROCESSES.get(name)
    if entry is None:
        return {"stopped": False, "reason": "not running"}

    process = entry["process"]
    if process.poll() is None:
        try:
            os.killpg(process.pid, signal.SIGINT)
        except ProcessLookupError:
            pass

        try:
            process.wait(timeout=4)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=2)

    log_file = entry.get("log_file")
    if log_file is not None:
        log_file.close()
    PROCESSES.pop(name, None)
    return {"stopped": True}


def start_process(name, command, log_name, interactive=False):
    if process_alive(name):
        info = process_info(name)
        info["started"] = False
        info["already_running"] = True
        return info

    LOG_ROOT.mkdir(parents=True, exist_ok=True)
    log_path = LOG_ROOT / log_name
    log_file = log_path.open("a", encoding="utf-8")
    log_file.write(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] {command}\n")
    log_file.flush()

    process = subprocess.Popen(
        ["bash", "-lc", bash_command(command)],
        cwd=str(WORKSPACE_ROOT),
        stdin=subprocess.PIPE if interactive else subprocess.DEVNULL,
        stdout=log_file,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        start_new_session=True,
    )

    started_at = time.time()
    PROCESSES[name] = {
        "process": process,
        "log_file": log_file,
        "log_path": log_path,
        "command": command,
        "interactive": interactive,
        "started_at": started_at,
    }

    time.sleep(0.3)
    info = process_info(name)
    info["started"] = info["running"]
    info["already_running"] = False
    return info


def send_process_input(name, text):
    entry = PROCESSES.get(name)
    if entry is None:
        return {"sent": False, "reason": "not running"}

    process = entry["process"]
    if process.poll() is not None:
        return {"sent": False, "reason": "process already exited", "returncode": process.poll()}
    if process.stdin is None:
        return {"sent": False, "reason": "process is not interactive"}

    try:
        process.stdin.write(text)
        process.stdin.flush()
    except BrokenPipeError:
        return {"sent": False, "reason": "stdin closed", "returncode": process.poll()}
    return {"sent": True}


def start_data_link_check(params):
    topic = normalize_scan_topic(params.get("scan_topic"))
    frames = int(params.get("frames") or 30)
    timeout = float(params.get("timeout") or 8.0)

    command = (
        "ros2 run lidar_data_link_demo scan_data_link_check "
        f"--scan-topic {shlex.quote(topic)} "
        f"--frames {frames} "
        f"--timeout {timeout} "
        "--exit-after-sample"
    )
    return start_process("data_link_check", command, "data_link_check.log")


def parse_distances(params):
    raw = params.get("distances")
    if isinstance(raw, list):
        values = [float(value) for value in raw]
    else:
        text = str(raw or "0.5,1.0,1.5")
        values = [float(item.strip()) for item in re.split(r"[,\s]+", text) if item.strip()]

    if not values:
        raise ValueError("测距精度测试至少需要 1 个距离点")
    for index, value in enumerate(values, start=1):
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"第 {index} 个测距距离必须是大于 0 的有限数值")
    return values


def normalize_scan_topic(value):
    topic = str(value or "").strip()
    if not topic or topic == "/real_scan":
        return "/scan"
    return topic


def parse_float_list(params, key, default_values, expected_len=None):
    raw = params.get(key)
    if isinstance(raw, list):
        values = [float(value) for value in raw]
    else:
        text = str(raw or " ".join(str(value) for value in default_values))
        values = [float(item.strip()) for item in re.split(r"[,\s]+", text) if item.strip()]

    if expected_len is not None and len(values) != expected_len:
        raise ValueError(f"{key} 需要正好 {expected_len} 个数值")
    if not values:
        raise ValueError(f"{key} 至少需要 1 个数值")
    return values


def start_range_accuracy(params):
    topic = normalize_scan_topic(params.get("scan_topic"))
    distances = parse_distances(params)
    frames = int(params.get("frames") or 100)
    timeout = float(params.get("timeout") or 25.0)
    center_angle = float(params.get("center_angle_deg") or 0.0)
    angle_window = float(params.get("angle_window_deg") or 6.0)
    distance_gate = float(params.get("distance_gate_m") or 0.30)
    settle_seconds = float(params.get("settle_seconds") or 1.0)
    test_label = params.get("test_label") or "front_board_distance"

    command = (
        "PYTHONUNBUFFERED=1 ros2 run lidar_data_link_demo range_accuracy_checker "
        f"--scan-topic {shlex.quote(topic)} "
        f"--distances {' '.join(shlex.quote(f'{value:.6f}') for value in distances)} "
        f"--frames {frames} "
        f"--timeout {timeout} "
        f"--center-angle-deg {center_angle} "
        f"--angle-window-deg {angle_window} "
        f"--distance-gate-m {distance_gate} "
        f"--settle-seconds {settle_seconds} "
        f"--test-label {shlex.quote(test_label)}"
    )
    return start_process("range_accuracy", command, "range_accuracy.log", interactive=True)


def start_near_blind_zone(params):
    topic = normalize_scan_topic(params.get("scan_topic"))
    distances = parse_float_list(params, "distances", [0.10, 0.15, 0.20, 0.25, 0.30])
    frames = int(params.get("frames") or 100)
    timeout = float(params.get("timeout") or 25.0)
    center_angle = float(params.get("center_angle_deg") or 0.0)
    angle_window = float(params.get("angle_window_deg") or 6.0)
    distance_gate = float(params.get("distance_gate_m") or 0.05)
    settle_seconds = float(params.get("settle_seconds") or 1.0)
    min_valid_rate = float(params.get("min_valid_frame_rate") or 0.90)
    max_rmse = float(params.get("max_rmse_m") or 0.03)
    required_passes = int(params.get("required_consecutive_passes") or 2)
    test_label = params.get("test_label") or "near_blind_zone"

    command = (
        "PYTHONUNBUFFERED=1 ros2 run lidar_data_link_demo near_blind_zone_checker "
        f"--scan-topic {shlex.quote(topic)} "
        f"--distances {' '.join(shlex.quote(f'{value:.6f}') for value in distances)} "
        f"--frames {frames} "
        f"--timeout {timeout} "
        f"--center-angle-deg {center_angle} "
        f"--angle-window-deg {angle_window} "
        f"--distance-gate-m {distance_gate} "
        f"--settle-seconds {settle_seconds} "
        f"--min-valid-frame-rate {min_valid_rate} "
        f"--max-rmse-m {max_rmse} "
        f"--required-consecutive-passes {required_passes} "
        f"--test-label {shlex.quote(test_label)}"
    )
    return start_process("near_blind_zone", command, "near_blind_zone.log", interactive=True)


def start_angle_accuracy(params):
    topic = normalize_scan_topic(params.get("scan_topic"))
    angles = parse_float_list(params, "angles", [-90.0, -45.0, 0.0, 45.0, 90.0])
    target_distance = float(params.get("target_distance_m") or 1.0)
    frames = int(params.get("frames") or 100)
    timeout = float(params.get("timeout") or 25.0)
    angle_window = float(params.get("angle_window_deg") or 10.0)
    distance_gate = float(params.get("distance_gate_m") or 0.30)
    settle_seconds = float(params.get("settle_seconds") or 1.0)
    test_label = params.get("test_label") or "angle_accuracy"

    command = (
        "PYTHONUNBUFFERED=1 ros2 run lidar_data_link_demo angle_accuracy_checker "
        f"--scan-topic {shlex.quote(topic)} "
        f"--angles {' '.join(shlex.quote(f'{value:.6f}') for value in angles)} "
        f"--target-distance-m {target_distance} "
        f"--frames {frames} "
        f"--timeout {timeout} "
        f"--angle-window-deg {angle_window} "
        f"--distance-gate-m {distance_gate} "
        f"--settle-seconds {settle_seconds} "
        f"--test-label {shlex.quote(test_label)}"
    )
    return start_process("angle_accuracy", command, "angle_accuracy.log", interactive=True)


def parse_light_conditions(params):
    raw_conditions = params.get("light_conditions")
    if isinstance(raw_conditions, list) and raw_conditions:
        labels = []
        lux_values = []
        for index, item in enumerate(raw_conditions, start=1):
            if not isinstance(item, dict):
                raise ValueError("光照条件需要包含标签和照度读数")
            lux = float(item.get("lux"))
            if lux < 0:
                raise ValueError("照度读数不能小于 0")
            label = str(item.get("label") or f"light_{index}").strip() or f"light_{index}"
            labels.append(label)
            lux_values.append(lux)
        return labels, lux_values

    lux_values = parse_float_list(params, "lux_values", [80.0, 300.0, 1000.0])
    raw_labels = params.get("light_labels")
    if isinstance(raw_labels, list) and raw_labels:
        labels = [str(value).strip() or f"light_{index}" for index, value in enumerate(raw_labels, start=1)]
    else:
        labels = [f"light_{index}" for index, _ in enumerate(lux_values, start=1)]
    if len(labels) != len(lux_values):
        raise ValueError("光照标签数量必须与照度读数数量一致")
    return labels, lux_values


def start_light_robustness(params):
    topic = normalize_scan_topic(params.get("scan_topic"))
    labels, lux_values = parse_light_conditions(params)
    target_distance = float(params.get("target_distance_m") or 1.0)
    frames = int(params.get("frames") or 100)
    timeout = float(params.get("timeout") or 25.0)
    center_angle = float(params.get("center_angle_deg") or 0.0)
    angle_window = float(params.get("angle_window_deg") or 6.0)
    distance_gate = float(params.get("distance_gate_m") or 0.30)
    outlier_error = float(params.get("outlier_error_m") or 0.10)
    settle_seconds = float(params.get("settle_seconds") or 1.0)
    test_label = params.get("test_label") or "light_robustness"

    command = (
        "PYTHONUNBUFFERED=1 ros2 run lidar_data_link_demo light_robustness_check "
        f"--scan-topic {shlex.quote(topic)} "
        f"--lux-values {' '.join(shlex.quote(f'{value:.6f}') for value in lux_values)} "
        f"--light-labels {' '.join(shlex.quote(label) for label in labels)} "
        f"--target-distance-m {target_distance} "
        f"--frames {frames} "
        f"--timeout {timeout} "
        f"--center-angle-deg {center_angle} "
        f"--angle-window-deg {angle_window} "
        f"--distance-gate-m {distance_gate} "
        f"--outlier-error-m {outlier_error} "
        f"--settle-seconds {settle_seconds} "
        f"--test-label {shlex.quote(test_label)}"
    )
    return start_process("light_robustness", command, "light_robustness.log", interactive=True)


def shell_values(values, digits=6):
    rendered = []
    for value in values:
        if isinstance(value, (int, float)) and math.isfinite(value):
            rendered.append(shlex.quote(f"{value:.{digits}f}"))
        else:
            rendered.append(shlex.quote(str(value)))
    return " ".join(rendered)


def optional_float_arg(name, value):
    if value in (None, ""):
        return ""
    numeric = float(value)
    if not math.isfinite(numeric):
        return ""
    return f" {name} {numeric}"


def parse_material_conditions(params):
    raw_conditions = params.get("material_conditions")
    if isinstance(raw_conditions, list) and raw_conditions:
        materials = []
        groups = []
        descriptions = []
        sample_ids = []
        surface_conditions = []
        for index, item in enumerate(raw_conditions, start=1):
            if not isinstance(item, dict):
                raise ValueError("材质条件需要包含材料名称")
            label = str(item.get("label") or item.get("material_label") or f"material_{index}").strip()
            group = str(item.get("group") or item.get("material_group") or "未分类").strip()
            description = str(item.get("description") or item.get("material_description") or "").strip()
            sample_id = str(item.get("sample_id") or item.get("material_sample_id") or "").strip()
            surface = str(item.get("surface_condition") or item.get("surface") or "").strip()
            if not label:
                raise ValueError(f"第 {index} 组材料名称不能为空")
            materials.append(label)
            groups.append(group or "未分类")
            descriptions.append(description)
            sample_ids.append(sample_id)
            surface_conditions.append(surface)
        return materials, groups, descriptions, sample_ids, surface_conditions

    return (
        ["白色哑光板", "黑色哑光板", "黑色橡胶", "透明玻璃", "金属板", "反光贴"],
        ["基准材料", "低反射材料", "低反射材料", "透明材料", "镜面材料", "强反射材料"],
        ["", "", "", "", "", ""],
        ["", "", "", "", "", ""],
        ["清洁", "清洁", "清洁", "清洁", "清洁", "清洁"],
    )


def start_material_response(params):
    topic = normalize_scan_topic(params.get("scan_topic"))
    materials, groups, descriptions, sample_ids, surface_conditions = parse_material_conditions(params)
    target_distance = float(params.get("target_distance_m") or 1.0)
    actual_target_distance = float(params.get("actual_target_distance_m") or target_distance)
    center_angle = float(params.get("center_angle_deg") or 0.0)
    planned_incidence = float(params.get("incidence_angle_deg") or 0.0)
    actual_incidence = float(params.get("actual_incidence_angle_deg") or planned_incidence)
    frames = int(params.get("frames") or 100)
    timeout = float(params.get("timeout") or 25.0)
    angle_window = float(params.get("angle_window_deg") or 6.0)
    distance_gate = float(params.get("distance_gate_m") or 0.30)
    outlier_error = float(params.get("outlier_error_m") or 0.10)
    settle_seconds = float(params.get("settle_seconds") or 1.0)
    test_label = params.get("test_label") or "material_response"

    command = (
        "PYTHONUNBUFFERED=1 ros2 run lidar_data_link_demo material_response_checker "
        f"--scan-topic {shlex.quote(topic)} "
        f"--materials {shell_values(materials)} "
        f"--material-groups {shell_values(groups)} "
        f"--material-descriptions {shell_values(descriptions)} "
        f"--material-sample-ids {shell_values(sample_ids)} "
        f"--surface-conditions {shell_values(surface_conditions)} "
        f"--target-distance-m {target_distance} "
        f"--actual-target-distance-m {actual_target_distance} "
        f"--center-angle-deg {center_angle} "
        f"--incidence-angle-deg {planned_incidence} "
        f"--actual-incidence-angle-deg {actual_incidence} "
        f"--frames {frames} "
        f"--timeout {timeout} "
        f"--angle-window-deg {angle_window} "
        f"--distance-gate-m {distance_gate} "
        f"--outlier-error-m {outlier_error} "
        f"--settle-seconds {settle_seconds} "
        f"--test-label {shlex.quote(test_label)}"
        f"{optional_float_arg('--background-distance-m', params.get('background_distance_m'))}"
        f"{optional_float_arg('--target-width-m', params.get('target_width_m'))}"
        f"{optional_float_arg('--target-height-m', params.get('target_height_m'))}"
    )
    return start_process("material_response", command, "material_response.log", interactive=True)


def parse_incidence_conditions(params):
    raw_conditions = params.get("incidence_conditions")
    if isinstance(raw_conditions, list) and raw_conditions:
        planned_angles = []
        actual_angles = []
        actual_distances = []
        target_distance = float(params.get("target_distance_m") or 1.0)
        for index, item in enumerate(raw_conditions, start=1):
            if not isinstance(item, dict):
                raise ValueError("入射角条件需要包含目标角度")
            planned = float(item.get("planned_angle_deg"))
            actual = float(item.get("actual_angle_deg") if item.get("actual_angle_deg") not in (None, "") else planned)
            distance = float(item.get("actual_target_distance_m") if item.get("actual_target_distance_m") not in (None, "") else target_distance)
            if planned < 0 or planned >= 90 or actual < 0 or actual >= 90:
                raise ValueError(f"第 {index} 组入射角必须满足 0 <= 角度 < 90")
            if distance <= 0:
                raise ValueError(f"第 {index} 组实测目标距离必须大于 0")
            planned_angles.append(planned)
            actual_angles.append(actual)
            actual_distances.append(distance)
        return planned_angles, actual_angles, actual_distances

    planned_angles = parse_float_list(params, "incidence_angles", [0.0, 15.0, 30.0, 45.0, 60.0])
    actual_angles = parse_float_list(params, "actual_incidence_angles", planned_angles, expected_len=len(planned_angles))
    actual_distances = parse_float_list(
        params,
        "actual_target_distances_m",
        [float(params.get("target_distance_m") or 1.0) for _ in planned_angles],
        expected_len=len(planned_angles),
    )
    return planned_angles, actual_angles, actual_distances


def start_incidence_angle(params):
    topic = normalize_scan_topic(params.get("scan_topic"))
    planned_angles, actual_angles, actual_distances = parse_incidence_conditions(params)
    target_distance = float(params.get("target_distance_m") or 1.0)
    frames = int(params.get("frames") or 100)
    timeout = float(params.get("timeout") or 25.0)
    center_angle = float(params.get("center_angle_deg") or 0.0)
    angle_window = float(params.get("angle_window_deg") or 6.0)
    distance_gate = float(params.get("distance_gate_m") or 0.30)
    outlier_error = float(params.get("outlier_error_m") or 0.10)
    settle_seconds = float(params.get("settle_seconds") or 1.0)
    material_label = str(params.get("material_label") or "白色哑光板").strip() or "白色哑光板"
    material_group = str(params.get("material_group") or "基准材料").strip() or "基准材料"
    material_description = str(params.get("material_description") or "").strip()
    material_sample_id = str(params.get("material_sample_id") or "").strip()
    surface_condition = str(params.get("surface_condition") or "清洁").strip()
    test_label = params.get("test_label") or "incidence_angle"

    command = (
        "PYTHONUNBUFFERED=1 ros2 run lidar_data_link_demo incidence_angle_checker "
        f"--scan-topic {shlex.quote(topic)} "
        f"--material-label {shlex.quote(material_label)} "
        f"--material-group {shlex.quote(material_group)} "
        f"--material-description {shlex.quote(material_description)} "
        f"--material-sample-id {shlex.quote(material_sample_id)} "
        f"--surface-condition {shlex.quote(surface_condition)} "
        f"--incidence-angles {shell_values(planned_angles)} "
        f"--actual-incidence-angles {shell_values(actual_angles)} "
        f"--target-distance-m {target_distance} "
        f"--actual-target-distances-m {shell_values(actual_distances)} "
        f"--center-angle-deg {center_angle} "
        f"--frames {frames} "
        f"--timeout {timeout} "
        f"--angle-window-deg {angle_window} "
        f"--distance-gate-m {distance_gate} "
        f"--outlier-error-m {outlier_error} "
        f"--settle-seconds {settle_seconds} "
        f"--test-label {shlex.quote(test_label)}"
        f"{optional_float_arg('--background-distance-m', params.get('background_distance_m'))}"
        f"{optional_float_arg('--target-width-m', params.get('target_width_m'))}"
        f"{optional_float_arg('--target-height-m', params.get('target_height_m'))}"
    )
    return start_process("incidence_angle", command, "incidence_angle.log", interactive=True)


def choice_value(params, key, allowed, default):
    value = str(params.get(key) or default).strip()
    return value if value in allowed else default


def start_motion_distortion_deskew(params):
    params = {
        key: params.get(key)
        for key in {
            "scan_topic",
            "imu_topic",
            "frames",
            "timeout",
            "static_init_seconds",
            "settle_seconds",
            "board_angle_min_deg",
            "board_angle_max_deg",
            "board_distance_min_m",
            "board_distance_max_m",
            "scan_time_reference",
            "scan_rotation_direction",
            "first_beam_angle_deg",
        }
    }
    topic = normalize_scan_topic(params.get("scan_topic"))
    imu_topic = str(params.get("imu_topic") or "/imu/data_raw").strip() or "/imu/data_raw"
    frames = int(params.get("frames") or 600)
    timeout = float(params.get("timeout") or 70.0)
    static_init = float(params.get("static_init_seconds") or 2.0)
    settle_seconds = float(params.get("settle_seconds") or 0.0)
    angle_min = float(params.get("board_angle_min_deg") or -180.0)
    angle_max = float(params.get("board_angle_max_deg") or 180.0)
    distance_min = float(params.get("board_distance_min_m") or 0.40)
    distance_max = float(params.get("board_distance_max_m") or 1.50)
    time_reference = choice_value(
        params,
        "scan_time_reference",
        {"first", "middle", "last"},
        "last",
    )
    rotation_direction = choice_value(
        params,
        "scan_rotation_direction",
        {"clockwise", "counterclockwise"},
        "clockwise",
    )
    first_beam_angle = float(params.get("first_beam_angle_deg") or 0.0)
    test_label = "imu_motion_deskew_V3_translation_rotation"

    command = (
        "PYTHONUNBUFFERED=1 ros2 run lidar_data_link_demo motion_distortion_deskew_checker "
        f"--scan-topic {shlex.quote(topic)} "
        f"--imu-topic {shlex.quote(imu_topic)} "
        f"--frames {frames} "
        f"--timeout {timeout} "
        f"--static-init-seconds {static_init} "
        f"--settle-seconds {settle_seconds} "
        f"--board-angle-min-deg {angle_min} "
        f"--board-angle-max-deg {angle_max} "
        f"--board-distance-min-m {distance_min} "
        f"--board-distance-max-m {distance_max} "
        f"--scan-time-reference {shlex.quote(time_reference)} "
        f"--scan-rotation-direction {shlex.quote(rotation_direction)} "
        f"--first-beam-angle-deg {first_beam_angle} "
        f"--output-dir {shlex.quote(str(DESKEW_REPLAY_RESULT_ROOT))} "
        f"--test-label {shlex.quote(test_label)}"
    )
    return start_process("motion_distortion_deskew", command, "motion_distortion_deskew.log", interactive=True)


def parse_result_json(run_dir):
    result_json = run_dir / "result.json"
    if result_json.exists():
        try:
            return json.loads(result_json.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return None
    return None


def extract_summary_value(summary_text, pattern):
    match = re.search(pattern, summary_text)
    return match.group(1).strip() if match else None


def build_report_table(summary_text, payload):
    metrics = payload.get("metrics", {}) if isinstance(payload, dict) else {}

    rows = [
        {
            "group": "基本信息",
            "name": "测试话题",
            "value": extract_summary_value(summary_text, r"scan_topic:\s*`([^`]+)`")
            or payload.get("scan_topic")
            or "--",
        },
        {
            "group": "基本信息",
            "name": "计划帧数",
            "value": extract_summary_value(summary_text, r"requested_frames:\s*([0-9]+)")
            or metrics.get("requested_frames")
            or "--",
        },
        {
            "group": "基本信息",
            "name": "实际接收帧数",
            "value": extract_summary_value(summary_text, r"received_frames:\s*([0-9]+)")
            or metrics.get("received_frames")
            or "--",
        },
        {
            "group": "LaserScan",
            "name": "frame_id",
            "value": extract_summary_value(summary_text, r"frame_ids:\s*([^，\n]+)")
            or ", ".join(metrics.get("frame_ids", []))
            or "--",
        },
        {
            "group": "LaserScan",
            "name": "每帧点数",
            "value": extract_summary_value(summary_text, r"point_count_unique:\s*([^，\n]+)")
            or ", ".join(str(v) for v in metrics.get("point_counts", []))
            or "--",
        },
        {
            "group": "LaserScan",
            "name": "有效点数量范围",
            "value": extract_summary_value(summary_text, r"finite_points_min_max:\s*([^，\n]+)")
            or (
                f"{metrics.get('finite_min')}..{metrics.get('finite_max')}"
                if metrics.get("finite_min") is not None
                else "--"
            ),
        },
        {
            "group": "时间戳",
            "name": "时间戳倒退次数",
            "value": extract_summary_value(summary_text, r"timestamp_reverse_count:\s*([0-9]+)")
            or metrics.get("timestamp_reverse_count")
            or "--",
        },
        {
            "group": "时间戳",
            "name": "平均帧间隔",
            "value": extract_summary_value(summary_text, r"mean_dt_s:\s*([0-9.]+)\s*s")
            or metrics.get("mean_dt_s")
            or "--",
        },
        {
            "group": "时间戳",
            "name": "最小帧间隔",
            "value": extract_summary_value(summary_text, r"min_dt_s:\s*([0-9.]+)\s*s")
            or metrics.get("min_dt_s")
            or "--",
        },
        {
            "group": "时间戳",
            "name": "最大帧间隔",
            "value": extract_summary_value(summary_text, r"max_dt_s:\s*([0-9.]+)\s*s")
            or metrics.get("max_dt_s")
            or "--",
        },
        {
            "group": "时间戳",
            "name": "帧间隔标准差",
            "value": extract_summary_value(summary_text, r"std_dt_s:\s*([0-9.]+)\s*s")
            or metrics.get("std_dt_s")
            or "--",
        },
        {
            "group": "时间戳",
            "name": "估计发布频率",
            "value": extract_summary_value(summary_text, r"estimated_rate_hz:\s*([0-9.]+)\s*Hz")
            or metrics.get("estimated_rate_hz")
            or "--",
        },
        {
            "group": "角度",
            "name": "扫描起始角",
            "value": extract_summary_value(summary_text, r"angle_min:\s*([0-9.\-]+)\s*rad")
            or metrics.get("angle_min")
            or "--",
        },
        {
            "group": "角度",
            "name": "扫描结束角",
            "value": extract_summary_value(summary_text, r"angle_max:\s*([0-9.\-]+)\s*rad")
            or metrics.get("angle_max")
            or "--",
        },
        {
            "group": "角度",
            "name": "角度分辨率",
            "value": extract_summary_value(summary_text, r"angle_increment:\s*([0-9.\-]+)\s*rad")
            or metrics.get("angle_increment")
            or "--",
        },
    ]
    return rows


def infer_report_from_csv(run_dir):
    csv_path = run_dir / "scan_metrics.csv"
    if not csv_path.exists():
        return None

    lines = csv_path.read_text(encoding="utf-8").splitlines()
    received_frames = max(0, len(lines) - 1)
    return {
        "run_time": run_dir.name,
        "verdict": {"status": "UNKNOWN" if received_frames else "FAIL"},
        "metrics": {"received_frames": received_frames},
    }


def report_summary(run_dir):
    payload = parse_result_json(run_dir) or infer_report_from_csv(run_dir) or {}
    metrics = payload.get("metrics", {})
    verdict = payload.get("verdict", {})
    return {
        "run_id": run_dir.name,
        "path": str(run_dir),
        "mtime": run_dir.stat().st_mtime,
        "status": verdict.get("status", "UNKNOWN"),
        "scan_topic": payload.get("scan_topic"),
        "received_frames": metrics.get("received_frames"),
        "estimated_rate_hz": metrics.get("estimated_rate_hz"),
        "summary_exists": (run_dir / "summary.md").exists(),
        "csv_exists": (run_dir / "scan_metrics.csv").exists(),
        "json_exists": (run_dir / "result.json").exists(),
    }


def list_reports(limit=None):
    if not RESULT_ROOT.exists():
        return []

    run_dirs = [path for path in RESULT_ROOT.iterdir() if path.is_dir()]
    run_dirs.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    if limit is not None:
        run_dirs = run_dirs[:limit]
    return [report_summary(run_dir) for run_dir in run_dirs]


def latest_report_after(started_at):
    for report in list_reports():
        if report["mtime"] >= started_at - 1.0 and report["summary_exists"]:
            return report
    return None


def read_report(run_id):
    run_id = Path(run_id).name
    run_dir = RESULT_ROOT / run_id
    if not run_dir.exists() or not run_dir.is_dir():
        raise FileNotFoundError(run_id)

    payload = parse_result_json(run_dir) or infer_report_from_csv(run_dir) or {}
    summary_path = run_dir / "summary.md"
    csv_path = run_dir / "scan_metrics.csv"
    summary_text = summary_path.read_text(encoding="utf-8") if summary_path.exists() else ""
    csv_text = csv_path.read_text(encoding="utf-8") if csv_path.exists() else ""
    return {
        "run_id": run_id,
        "path": str(run_dir),
        "payload": payload,
        "summary": summary_text,
        "csv": csv_text,
        "table": build_report_table(summary_text, payload),
    }


def read_csv_dicts(path):
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8")
    return list(csv.DictReader(text.splitlines()))


def sum_row_int(rows, key):
    total = 0
    for row in rows:
        try:
            total += int(float(row.get(key) or 0))
        except ValueError:
            pass
    return total


def result_dir_mtime(run_dir):
    mtimes = [run_dir.stat().st_mtime]
    for path in run_dir.iterdir():
        if path.is_file():
            mtimes.append(path.stat().st_mtime)
    return max(mtimes)


def deskew_raw_points_path(run_dir):
    return run_dir / "scan_roi_raw_points.csv"


def deskew_corrected_points_path(run_dir):
    return run_dir / "scan_roi_deskewed_points.csv"


def deskew_frame_metrics_path(run_dir):
    return run_dir / "frame_metrics.csv"


def csv_frame_indexes(path):
    if not path.exists():
        return set()

    indexes = set()
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            try:
                indexes.add(int(float(row.get("frame_index") or "")))
            except ValueError:
                continue
    return indexes


def deskew_run_frames(run_dir):
    raw_frames = csv_frame_indexes(deskew_raw_points_path(run_dir))
    corrected_frames = csv_frame_indexes(deskew_corrected_points_path(run_dir))
    return sorted(raw_frames | corrected_frames)


def deskew_run_summary(run_dir):
    raw_path = deskew_raw_points_path(run_dir)
    corrected_path = deskew_corrected_points_path(run_dir)
    metrics_path = deskew_frame_metrics_path(run_dir)
    frames = deskew_run_frames(run_dir)
    return {
        "run_id": run_dir.name,
        "mtime": result_dir_mtime(run_dir),
        "frame_count": len(frames),
        "first_frame": frames[0] if frames else None,
        "last_frame": frames[-1] if frames else None,
        "available_frames": frames,
        "raw_csv_exists": raw_path.exists(),
        "deskewed_csv_exists": corrected_path.exists(),
        "frame_metrics_exists": metrics_path.exists(),
    }


def list_deskew_run_dirs(limit=None):
    if not DESKEW_REPLAY_RESULT_ROOT.exists():
        return []

    run_dirs = [
        path for path in DESKEW_REPLAY_RESULT_ROOT.iterdir()
        if path.is_dir()
        and (
            deskew_raw_points_path(path).exists()
            or deskew_corrected_points_path(path).exists()
            or deskew_frame_metrics_path(path).exists()
        )
    ]
    run_dirs.sort(key=result_dir_mtime, reverse=True)
    if limit is not None:
        run_dirs = run_dirs[:limit]
    return run_dirs


def deskew_light_summary(run_dir):
    return {
        "run_id": run_dir.name,
        "mtime": result_dir_mtime(run_dir),
        "raw_csv_exists": deskew_raw_points_path(run_dir).exists(),
        "deskewed_csv_exists": deskew_corrected_points_path(run_dir).exists(),
        "frame_metrics_exists": deskew_frame_metrics_path(run_dir).exists(),
    }


def list_deskew_replay_runs(limit=None):
    run_dirs = list_deskew_run_dirs(limit=limit)
    return [deskew_run_summary(run_dir) for run_dir in run_dirs]


def list_deskew_light_runs(limit=None):
    return [deskew_light_summary(run_dir) for run_dir in list_deskew_run_dirs(limit=limit)]


def latest_deskew_report_after(started_at):
    for report in list_deskew_light_runs(limit=10):
        if report["mtime"] >= started_at - 1.0:
            return report
    return None


def summarize_deskew_metric_rows(rows):
    raw_rmse = [optional_float(row.get("raw_line_rmse_m")) for row in rows]
    deskewed_rmse = [optional_float(row.get("deskewed_line_rmse_m")) for row in rows]
    improvements = [optional_float(row.get("improvement_ratio")) for row in rows]
    raw_rmse = [value for value in raw_rmse if value is not None]
    deskewed_rmse = [value for value in deskewed_rmse if value is not None]
    improvements = [value for value in improvements if value is not None]
    return {
        "metric_frame_count": len(rows),
        "mean_raw_line_rmse_m": sum(raw_rmse) / len(raw_rmse) if raw_rmse else None,
        "mean_deskewed_line_rmse_m": sum(deskewed_rmse) / len(deskewed_rmse) if deskewed_rmse else None,
        "mean_improvement_ratio": sum(improvements) / len(improvements) if improvements else None,
    }


def optional_float(value):
    if value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def optional_int(value):
    number = optional_float(value)
    if number is None:
        return None
    return int(number)


def read_csv_frame_rows(path, frame_index):
    if not path.exists():
        return []

    rows = []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            try:
                current_frame = int(float(row.get("frame_index") or ""))
            except ValueError:
                continue
            if current_frame == frame_index:
                rows.append(row)
    return rows


def deskew_raw_point(row):
    return {
        "beam_index": optional_int(row.get("beam_index")),
        "x": optional_float(row.get("raw_x_m")),
        "y": optional_float(row.get("raw_y_m")),
        "range_m": optional_float(row.get("range_m")),
        "angle_deg": optional_float(row.get("angle_deg")),
    }


def deskew_corrected_point(row):
    return {
        "beam_index": optional_int(row.get("beam_index")),
        "x": optional_float(row.get("deskewed_x_m")),
        "y": optional_float(row.get("deskewed_y_m")),
        "raw_x": optional_float(row.get("raw_x_m")),
        "raw_y": optional_float(row.get("raw_y_m")),
        "range_m": optional_float(row.get("range_m")),
        "angle_deg": optional_float(row.get("angle_deg")),
        "yaw_delta_deg": optional_float(row.get("yaw_delta_deg")),
        "translation_norm_m": optional_float(row.get("translation_norm_m")),
    }


def clean_points(points):
    return [
        point for point in points
        if point.get("x") is not None and point.get("y") is not None
    ]


def max_abs_value(rows, key):
    values = [
        abs(value) for value in (optional_float(row.get(key)) for row in rows)
        if value is not None
    ]
    return max(values) if values else None


def first_float_value(rows, key):
    for row in rows:
        value = optional_float(row.get(key))
        if value is not None:
            return value
    return None


def neighboring_frames(frames, requested_frame):
    previous_frame = None
    next_frame = None
    for frame in frames:
        if frame < requested_frame:
            previous_frame = frame
        elif frame > requested_frame:
            next_frame = frame
            break
    return previous_frame, next_frame


def read_deskew_replay_frame(params):
    run_id = Path(params.get("run_id") or "").name
    if not run_id:
        return {
            "ok": False,
            "message": "请选择一组去畸变结果数据。",
        }

    run_dir = DESKEW_REPLAY_RESULT_ROOT / run_id
    if not run_dir.exists() or not run_dir.is_dir():
        raise FileNotFoundError(run_id)

    frames = deskew_run_frames(run_dir)
    if not frames:
        return {
            "ok": False,
            "run_id": run_id,
            "message": "当前结果数据没有可回放的帧。",
            "available_frames": [],
        }

    frame_text = str(params.get("frame_index") or "").strip()
    requested_frame = None
    if frame_text:
        if not re.fullmatch(r"-?\d+", frame_text):
            return {
                "ok": False,
                "run_id": run_id,
                "error_code": "invalid_frame_number",
                "message": "帧号必须是整数。",
                "available_frames": frames,
            }
        requested_frame = int(frame_text)
        if requested_frame < 1:
            return {
                "ok": False,
                "run_id": run_id,
                "error_code": "invalid_frame_number",
                "message": "帧号不能小于 1。",
                "available_frames": frames,
            }
    if requested_frame is not None and requested_frame not in frames:
        previous_frame, next_frame = neighboring_frames(frames, requested_frame)
        neighbor_text = []
        if previous_frame is not None:
            neighbor_text.append(f"前一帧 {previous_frame}")
        if next_frame is not None:
            neighbor_text.append(f"后一帧 {next_frame}")
        neighbor_message = f"可参考相邻帧：{'，'.join(neighbor_text)}。" if neighbor_text else ""
        return {
            "ok": False,
            "run_id": run_id,
            "error_code": "frame_not_found",
            "requested_frame": requested_frame,
            "message": (
                f"没有找到帧号 {requested_frame}。"
                f"当前数据组共有 {len(frames)} 个可回放帧，帧号范围 {frames[0]} 到 {frames[-1]}，"
                "但中间可能存在跳号。"
                f"{neighbor_message}"
            ),
            "available_frames": frames,
            "previous_frame": previous_frame,
            "next_frame": next_frame,
        }

    frame_index = requested_frame if requested_frame is not None else frames[0]
    raw_path = deskew_raw_points_path(run_dir)
    corrected_path = deskew_corrected_points_path(run_dir)
    raw_rows = read_csv_frame_rows(raw_path, frame_index)
    corrected_rows = read_csv_frame_rows(corrected_path, frame_index)
    raw_points = clean_points([deskew_raw_point(row) for row in raw_rows])
    corrected_points = clean_points([deskew_corrected_point(row) for row in corrected_rows])

    warnings = []
    if not raw_path.exists():
        warnings.append("当前结果数据缺少去畸变前点文件。")
    if not corrected_path.exists():
        warnings.append("当前结果数据缺少去畸变后点文件。")
    if raw_path.exists() and not raw_points:
        warnings.append("当前帧没有去畸变前点数据。")
    if corrected_path.exists() and not corrected_points:
        warnings.append("当前帧没有去畸变后点数据。")

    return {
        "ok": True,
        "run_id": run_id,
        "frame_index": frame_index,
        "frame_position": frames.index(frame_index) + 1,
        "frame_count": len(frames),
        "available_frames": frames,
        "raw_points": raw_points,
        "deskewed_points": corrected_points,
        "summary": {
            "raw_count": len(raw_points),
            "deskewed_count": len(corrected_points),
            "scan_stamp_s": (
                first_float_value(corrected_rows, "scan_stamp_s")
                if corrected_rows else first_float_value(raw_rows, "scan_stamp_s")
            ),
            "max_translation_norm_m": max_abs_value(corrected_rows, "translation_norm_m"),
            "max_abs_yaw_delta_deg": max_abs_value(corrected_rows, "yaw_delta_deg"),
            "warnings": warnings,
        },
    }


def read_deskew_replay_metrics(params):
    run_id = Path(params.get("run_id") or "").name
    if not run_id:
        return {"ok": False, "message": "请选择一组去畸变结果数据。"}

    run_dir = DESKEW_REPLAY_RESULT_ROOT / run_id
    if not run_dir.exists() or not run_dir.is_dir():
        raise FileNotFoundError(run_id)

    rows = read_csv_dicts(deskew_frame_metrics_path(run_dir))
    return {
        "ok": True,
        "run_id": run_id,
        "summary": summarize_deskew_metric_rows(rows),
        "rows": rows,
        "rows_total": len(rows),
        "rows_loaded": len(rows),
    }


def range_report_mtime(run_dir):
    return result_dir_mtime(run_dir)


def summarize_range_rows(rows):
    if not rows:
        return {
            "status": "UNKNOWN",
            "distance_count": 0,
            "valid_count": 0,
            "requested_frames": 0,
            "received_frames": 0,
        }

    valid_count = sum(1 for row in rows if row.get("status") == "valid")
    requested_frames = sum_row_int(rows, "requested_frames")
    received_frames = sum_row_int(rows, "received_frames")

    return {
        "status": "PASS" if valid_count == len(rows) else "FAIL",
        "distance_count": len(rows),
        "valid_count": valid_count,
        "requested_frames": requested_frames,
        "received_frames": received_frames,
    }


def range_report_summary(run_dir):
    rows = read_csv_dicts(run_dir / "distance_summary.csv")
    summary = summarize_range_rows(rows)
    return {
        "run_id": run_dir.name,
        "path": str(run_dir),
        "mtime": range_report_mtime(run_dir),
        "status": summary["status"],
        "distance_count": summary["distance_count"],
        "valid_count": summary["valid_count"],
        "requested_frames": summary["requested_frames"],
        "received_frames": summary["received_frames"],
        "summary_exists": (run_dir / "summary.md").exists(),
        "distance_csv_exists": (run_dir / "distance_summary.csv").exists(),
        "frame_csv_exists": (run_dir / "frame_metrics.csv").exists(),
    }


def list_range_reports(limit=None):
    if not RANGE_ACCURACY_RESULT_ROOT.exists():
        return []

    run_dirs = [
        path
        for path in RANGE_ACCURACY_RESULT_ROOT.iterdir()
        if path.is_dir()
        and (
            (path / "summary.md").exists()
            or (path / "distance_summary.csv").exists()
            or (path / "frame_metrics.csv").exists()
        )
    ]
    run_dirs.sort(key=range_report_mtime, reverse=True)
    if limit is not None:
        run_dirs = run_dirs[:limit]
    return [range_report_summary(run_dir) for run_dir in run_dirs]


def latest_range_report_after(started_at):
    for report in list_range_reports():
        if report["mtime"] >= started_at - 1.0 and report["summary_exists"]:
            return report
    return None


def read_range_report(run_id):
    run_id = Path(run_id).name
    run_dir = RANGE_ACCURACY_RESULT_ROOT / run_id
    if not run_dir.exists() or not run_dir.is_dir():
        raise FileNotFoundError(run_id)

    summary_path = run_dir / "summary.md"
    distance_path = run_dir / "distance_summary.csv"
    frame_path = run_dir / "frame_metrics.csv"
    summary_text = summary_path.read_text(encoding="utf-8") if summary_path.exists() else ""
    distance_csv = distance_path.read_text(encoding="utf-8") if distance_path.exists() else ""
    frame_csv = frame_path.read_text(encoding="utf-8") if frame_path.exists() else ""
    distance_rows = read_csv_dicts(distance_path)
    frame_rows = read_csv_dicts(frame_path)
    return {
        "run_id": run_id,
        "path": str(run_dir),
        "summary": summary_text,
        "distance_csv": distance_csv,
        "frame_csv": frame_csv,
        "distance_rows": distance_rows,
        "summary_rows": distance_rows,
        "frame_rows": frame_rows,
        "frame_rows_total": len(frame_rows),
        "frame_rows_loaded": len(frame_rows),
        "summary_status": summarize_range_rows(distance_rows),
    }


def bool_from_pass_text(value):
    return str(value or "").strip().upper() == "PASS"


def is_valid_status_text(value):
    text = str(value or "")
    return text == "valid" or text.startswith("valid_with_") or text == "timeout_with_valid_frames"


def parse_run_status_from_summary(summary_text):
    status_match = re.search(r"-\s*测试状态:\s*\**([A-Z_]+)\**", summary_text or "")
    note_match = re.search(r"-\s*状态说明:\s*(.+)", summary_text or "")
    return {
        "run_status": status_match.group(1).strip() if status_match else None,
        "run_status_note": note_match.group(1).strip() if note_match else None,
    }


def infer_metrics_run_status(rows, test_name):
    if not rows:
        return {
            "run_status": "NO_DATA",
            "run_status_note": f"未发现{test_name}结果表，无法形成指标。",
        }
    if all(sum_row_int([row], "received_frames") == 0 for row in rows):
        return {
            "run_status": "DATA_INSUFFICIENT",
            "run_status_note": "所有测试条件均未收到扫描数据，请先检查雷达数据是否正在发布。",
        }
    if all(sum_row_int([row], "valid_frames") == 0 for row in rows):
        return {
            "run_status": "DATA_INSUFFICIENT",
            "run_status_note": "所有测试条件均未提取到目标点，请检查目标距离、方向和目标识别区域。",
        }
    if any(sum_row_int([row], "valid_frames") == 0 for row in rows):
        return {
            "run_status": "METRICS_ONLY_WITH_WARNINGS",
            "run_status_note": "已生成统计指标，但部分测试条件没有有效目标帧。",
        }
    if any(sum_row_int([row], "abnormal_frames") > 0 for row in rows):
        return {
            "run_status": "METRICS_ONLY_WITH_WARNINGS",
            "run_status_note": "已生成统计指标，但存在异常帧或扫描数据异常。",
        }
    return {
        "run_status": "METRICS_ONLY",
        "run_status_note": "已生成统计指标，可结合页面参考阈值继续分析。",
    }


def metrics_run_status(rows, summary_text, test_name):
    parsed = parse_run_status_from_summary(summary_text)
    if parsed["run_status"]:
        return parsed
    return infer_metrics_run_status(rows, test_name)


def summarize_near_rows(rows, summary_text=""):
    if not rows:
        return {
            "status": "UNKNOWN",
            "distance_count": 0,
            "pass_count": 0,
            "requested_frames": 0,
            "received_frames": 0,
            "estimated_min_distance_m": None,
        }

    pass_count = sum(1 for row in rows if bool_from_pass_text(row.get("pass_distance_point")))
    requested_frames = sum_row_int(rows, "requested_frames")
    received_frames = sum_row_int(rows, "received_frames")

    estimated = None
    estimated_match = re.search(r"估计最小稳定检测距离(?:为)?\s*\**([0-9.]+)\s*m", summary_text)
    if estimated_match:
        estimated = safe_number(estimated_match.group(1), float)

    return {
        "status": "PASS" if estimated is not None else "FAIL",
        "distance_count": len(rows),
        "pass_count": pass_count,
        "requested_frames": requested_frames,
        "received_frames": received_frames,
        "estimated_min_distance_m": estimated,
    }


def near_report_summary(run_dir):
    rows = read_csv_dicts(run_dir / "distance_summary.csv")
    summary_path = run_dir / "summary.md"
    summary_text = summary_path.read_text(encoding="utf-8") if summary_path.exists() else ""
    summary = summarize_near_rows(rows, summary_text)
    return {
        "run_id": run_dir.name,
        "path": str(run_dir),
        "mtime": result_dir_mtime(run_dir),
        "status": summary["status"],
        "distance_count": summary["distance_count"],
        "pass_count": summary["pass_count"],
        "requested_frames": summary["requested_frames"],
        "received_frames": summary["received_frames"],
        "estimated_min_distance_m": summary["estimated_min_distance_m"],
        "summary_exists": summary_path.exists(),
        "distance_csv_exists": (run_dir / "distance_summary.csv").exists(),
        "frame_csv_exists": (run_dir / "frame_metrics.csv").exists(),
    }


def list_near_reports(limit=None):
    if not NEAR_BLIND_ZONE_RESULT_ROOT.exists():
        return []
    run_dirs = [
        path
        for path in NEAR_BLIND_ZONE_RESULT_ROOT.iterdir()
        if path.is_dir()
        and (
            (path / "summary.md").exists()
            or (path / "distance_summary.csv").exists()
            or (path / "frame_metrics.csv").exists()
        )
    ]
    run_dirs.sort(key=result_dir_mtime, reverse=True)
    if limit is not None:
        run_dirs = run_dirs[:limit]
    return [near_report_summary(run_dir) for run_dir in run_dirs]


def latest_near_report_after(started_at):
    for report in list_near_reports():
        if report["mtime"] >= started_at - 1.0 and report["summary_exists"]:
            return report
    return None


def read_near_report(run_id):
    run_id = Path(run_id).name
    run_dir = NEAR_BLIND_ZONE_RESULT_ROOT / run_id
    if not run_dir.exists() or not run_dir.is_dir():
        raise FileNotFoundError(run_id)

    summary_path = run_dir / "summary.md"
    distance_path = run_dir / "distance_summary.csv"
    frame_path = run_dir / "frame_metrics.csv"
    summary_text = summary_path.read_text(encoding="utf-8") if summary_path.exists() else ""
    distance_csv = distance_path.read_text(encoding="utf-8") if distance_path.exists() else ""
    frame_csv = frame_path.read_text(encoding="utf-8") if frame_path.exists() else ""
    distance_rows = read_csv_dicts(distance_path)
    frame_rows = read_csv_dicts(frame_path)
    return {
        "run_id": run_id,
        "path": str(run_dir),
        "summary": summary_text,
        "distance_csv": distance_csv,
        "frame_csv": frame_csv,
        "distance_rows": distance_rows,
        "summary_rows": distance_rows,
        "frame_rows": frame_rows,
        "frame_rows_total": len(frame_rows),
        "frame_rows_loaded": len(frame_rows),
        "summary_status": summarize_near_rows(distance_rows, summary_text),
    }


def summarize_angle_rows(rows):
    if not rows:
        return {
            "status": "UNKNOWN",
            "angle_count": 0,
            "valid_count": 0,
            "requested_frames": 0,
            "received_frames": 0,
        }

    valid_count = sum(1 for row in rows if is_valid_status_text(row.get("status")))
    requested_frames = sum_row_int(rows, "requested_frames")
    received_frames = sum_row_int(rows, "received_frames")

    return {
        "status": "UNKNOWN",
        "angle_count": len(rows),
        "valid_count": valid_count,
        "requested_frames": requested_frames,
        "received_frames": received_frames,
    }


def angle_report_summary(run_dir):
    rows = read_csv_dicts(run_dir / "angle_summary.csv")
    summary = summarize_angle_rows(rows)
    return {
        "run_id": run_dir.name,
        "path": str(run_dir),
        "mtime": result_dir_mtime(run_dir),
        "status": summary["status"],
        "angle_count": summary["angle_count"],
        "valid_count": summary["valid_count"],
        "requested_frames": summary["requested_frames"],
        "received_frames": summary["received_frames"],
        "summary_exists": (run_dir / "summary.md").exists(),
        "angle_csv_exists": (run_dir / "angle_summary.csv").exists(),
        "frame_csv_exists": (run_dir / "frame_metrics.csv").exists(),
    }


def list_angle_reports(limit=None):
    if not ANGLE_ACCURACY_RESULT_ROOT.exists():
        return []
    run_dirs = [
        path
        for path in ANGLE_ACCURACY_RESULT_ROOT.iterdir()
        if path.is_dir()
        and (
            (path / "summary.md").exists()
            or (path / "angle_summary.csv").exists()
            or (path / "frame_metrics.csv").exists()
        )
    ]
    run_dirs.sort(key=result_dir_mtime, reverse=True)
    if limit is not None:
        run_dirs = run_dirs[:limit]
    return [angle_report_summary(run_dir) for run_dir in run_dirs]


def latest_angle_report_after(started_at):
    for report in list_angle_reports():
        if report["mtime"] >= started_at - 1.0 and report["summary_exists"]:
            return report
    return None


def read_angle_report(run_id):
    run_id = Path(run_id).name
    run_dir = ANGLE_ACCURACY_RESULT_ROOT / run_id
    if not run_dir.exists() or not run_dir.is_dir():
        raise FileNotFoundError(run_id)

    summary_path = run_dir / "summary.md"
    angle_path = run_dir / "angle_summary.csv"
    frame_path = run_dir / "frame_metrics.csv"
    summary_text = summary_path.read_text(encoding="utf-8") if summary_path.exists() else ""
    angle_csv = angle_path.read_text(encoding="utf-8") if angle_path.exists() else ""
    frame_csv = frame_path.read_text(encoding="utf-8") if frame_path.exists() else ""
    angle_rows = read_csv_dicts(angle_path)
    frame_rows = read_csv_dicts(frame_path)
    return {
        "run_id": run_id,
        "path": str(run_dir),
        "summary": summary_text,
        "angle_csv": angle_csv,
        "frame_csv": frame_csv,
        "angle_rows": angle_rows,
        "summary_rows": angle_rows,
        "frame_rows": frame_rows,
        "frame_rows_total": len(frame_rows),
        "frame_rows_loaded": len(frame_rows),
        "summary_status": summarize_angle_rows(angle_rows),
    }


def summarize_light_rows(rows):
    if not rows:
        return {
            "status": "UNKNOWN",
            "condition_count": 0,
            "valid_count": 0,
            "requested_frames": 0,
            "received_frames": 0,
        }

    valid_count = sum(1 for row in rows if is_valid_status_text(row.get("status")))
    requested_frames = sum_row_int(rows, "requested_frames")
    received_frames = sum_row_int(rows, "received_frames")

    return {
        "status": "UNKNOWN",
        "condition_count": len(rows),
        "valid_count": valid_count,
        "requested_frames": requested_frames,
        "received_frames": received_frames,
    }


def light_report_summary(run_dir):
    rows = read_csv_dicts(run_dir / "light_summary.csv")
    summary_path = run_dir / "summary.md"
    summary_text = summary_path.read_text(encoding="utf-8") if summary_path.exists() else ""
    summary = summarize_light_rows(rows)
    run_state = metrics_run_status(rows, summary_text, "光照鲁棒性")
    return {
        "run_id": run_dir.name,
        "path": str(run_dir),
        "mtime": result_dir_mtime(run_dir),
        "status": summary["status"],
        "run_status": run_state["run_status"],
        "run_status_note": run_state["run_status_note"],
        "condition_count": summary["condition_count"],
        "valid_count": summary["valid_count"],
        "requested_frames": summary["requested_frames"],
        "received_frames": summary["received_frames"],
        "summary_exists": summary_path.exists(),
        "light_csv_exists": (run_dir / "light_summary.csv").exists(),
        "frame_csv_exists": (run_dir / "frame_metrics.csv").exists(),
    }


def list_light_reports(limit=None):
    if not LIGHT_ROBUSTNESS_RESULT_ROOT.exists():
        return []
    run_dirs = [
        path
        for path in LIGHT_ROBUSTNESS_RESULT_ROOT.iterdir()
        if path.is_dir()
        and (
            (path / "summary.md").exists()
            or (path / "light_summary.csv").exists()
            or (path / "frame_metrics.csv").exists()
        )
    ]
    run_dirs.sort(key=result_dir_mtime, reverse=True)
    if limit is not None:
        run_dirs = run_dirs[:limit]
    return [light_report_summary(run_dir) for run_dir in run_dirs]


def latest_light_report_after(started_at):
    for report in list_light_reports():
        if report["mtime"] >= started_at - 1.0 and report["summary_exists"]:
            return report
    return None


def read_light_report(run_id):
    run_id = Path(run_id).name
    run_dir = LIGHT_ROBUSTNESS_RESULT_ROOT / run_id
    if not run_dir.exists() or not run_dir.is_dir():
        raise FileNotFoundError(run_id)

    summary_path = run_dir / "summary.md"
    light_path = run_dir / "light_summary.csv"
    frame_path = run_dir / "frame_metrics.csv"
    summary_text = summary_path.read_text(encoding="utf-8") if summary_path.exists() else ""
    light_csv = light_path.read_text(encoding="utf-8") if light_path.exists() else ""
    frame_csv = frame_path.read_text(encoding="utf-8") if frame_path.exists() else ""
    light_rows = read_csv_dicts(light_path)
    frame_rows = read_csv_dicts(frame_path)
    run_state = metrics_run_status(light_rows, summary_text, "光照鲁棒性")
    return {
        "run_id": run_id,
        "path": str(run_dir),
        "summary": summary_text,
        "light_csv": light_csv,
        "frame_csv": frame_csv,
        "light_rows": light_rows,
        "summary_rows": light_rows,
        "frame_rows": frame_rows,
        "frame_rows_total": len(frame_rows),
        "frame_rows_loaded": len(frame_rows),
        "summary_status": summarize_light_rows(light_rows),
        "run_status": run_state["run_status"],
        "run_status_note": run_state["run_status_note"],
    }


def summarize_condition_rows(rows, count_key):
    if not rows:
        return {
            "status": "UNKNOWN",
            count_key: 0,
            "valid_count": 0,
            "requested_frames": 0,
            "received_frames": 0,
        }

    valid_count = sum(1 for row in rows if is_valid_status_text(row.get("status")))
    requested_frames = sum_row_int(rows, "requested_frames")
    received_frames = sum_row_int(rows, "received_frames")

    return {
        "status": "UNKNOWN",
        count_key: len(rows),
        "valid_count": valid_count,
        "requested_frames": requested_frames,
        "received_frames": received_frames,
    }


def material_report_summary(run_dir):
    rows = read_csv_dicts(run_dir / "material_summary.csv")
    summary_path = run_dir / "summary.md"
    summary_text = summary_path.read_text(encoding="utf-8") if summary_path.exists() else ""
    summary = summarize_condition_rows(rows, "material_count")
    run_state = metrics_run_status(rows, summary_text, "材质响应")
    return {
        "run_id": run_dir.name,
        "path": str(run_dir),
        "mtime": result_dir_mtime(run_dir),
        "status": summary["status"],
        "run_status": run_state["run_status"],
        "run_status_note": run_state["run_status_note"],
        "material_count": summary["material_count"],
        "valid_count": summary["valid_count"],
        "requested_frames": summary["requested_frames"],
        "received_frames": summary["received_frames"],
        "summary_exists": summary_path.exists(),
        "material_csv_exists": (run_dir / "material_summary.csv").exists(),
        "frame_csv_exists": (run_dir / "frame_metrics.csv").exists(),
    }


def list_material_reports(limit=None):
    if not MATERIAL_RESPONSE_RESULT_ROOT.exists():
        return []
    run_dirs = [
        path
        for path in MATERIAL_RESPONSE_RESULT_ROOT.iterdir()
        if path.is_dir()
        and (
            (path / "summary.md").exists()
            or (path / "material_summary.csv").exists()
            or (path / "frame_metrics.csv").exists()
        )
    ]
    run_dirs.sort(key=result_dir_mtime, reverse=True)
    if limit is not None:
        run_dirs = run_dirs[:limit]
    return [material_report_summary(run_dir) for run_dir in run_dirs]


def latest_material_report_after(started_at):
    for report in list_material_reports():
        if report["mtime"] >= started_at - 1.0 and report["summary_exists"]:
            return report
    return None


def read_material_report(run_id):
    run_id = Path(run_id).name
    run_dir = MATERIAL_RESPONSE_RESULT_ROOT / run_id
    if not run_dir.exists() or not run_dir.is_dir():
        raise FileNotFoundError(run_id)

    summary_path = run_dir / "summary.md"
    material_path = run_dir / "material_summary.csv"
    frame_path = run_dir / "frame_metrics.csv"
    summary_text = summary_path.read_text(encoding="utf-8") if summary_path.exists() else ""
    material_csv = material_path.read_text(encoding="utf-8") if material_path.exists() else ""
    frame_csv = frame_path.read_text(encoding="utf-8") if frame_path.exists() else ""
    material_rows = read_csv_dicts(material_path)
    frame_rows = read_csv_dicts(frame_path)
    run_state = metrics_run_status(material_rows, summary_text, "材质响应")
    return {
        "run_id": run_id,
        "path": str(run_dir),
        "summary": summary_text,
        "material_csv": material_csv,
        "frame_csv": frame_csv,
        "material_rows": material_rows,
        "summary_rows": material_rows,
        "frame_rows": frame_rows,
        "frame_rows_total": len(frame_rows),
        "frame_rows_loaded": len(frame_rows),
        "summary_status": summarize_condition_rows(material_rows, "material_count"),
        "run_status": run_state["run_status"],
        "run_status_note": run_state["run_status_note"],
    }


def incidence_report_summary(run_dir):
    rows = read_csv_dicts(run_dir / "incidence_angle_summary.csv")
    summary_path = run_dir / "summary.md"
    summary_text = summary_path.read_text(encoding="utf-8") if summary_path.exists() else ""
    summary = summarize_condition_rows(rows, "angle_count")
    run_state = metrics_run_status(rows, summary_text, "入射角响应")
    return {
        "run_id": run_dir.name,
        "path": str(run_dir),
        "mtime": result_dir_mtime(run_dir),
        "status": summary["status"],
        "run_status": run_state["run_status"],
        "run_status_note": run_state["run_status_note"],
        "angle_count": summary["angle_count"],
        "valid_count": summary["valid_count"],
        "requested_frames": summary["requested_frames"],
        "received_frames": summary["received_frames"],
        "summary_exists": summary_path.exists(),
        "incidence_csv_exists": (run_dir / "incidence_angle_summary.csv").exists(),
        "frame_csv_exists": (run_dir / "frame_metrics.csv").exists(),
    }


def list_incidence_reports(limit=None):
    if not INCIDENCE_ANGLE_RESULT_ROOT.exists():
        return []
    run_dirs = [
        path
        for path in INCIDENCE_ANGLE_RESULT_ROOT.iterdir()
        if path.is_dir()
        and (
            (path / "summary.md").exists()
            or (path / "incidence_angle_summary.csv").exists()
            or (path / "frame_metrics.csv").exists()
        )
    ]
    run_dirs.sort(key=result_dir_mtime, reverse=True)
    if limit is not None:
        run_dirs = run_dirs[:limit]
    return [incidence_report_summary(run_dir) for run_dir in run_dirs]


def latest_incidence_report_after(started_at):
    for report in list_incidence_reports():
        if report["mtime"] >= started_at - 1.0 and report["summary_exists"]:
            return report
    return None


def read_incidence_report(run_id):
    run_id = Path(run_id).name
    run_dir = INCIDENCE_ANGLE_RESULT_ROOT / run_id
    if not run_dir.exists() or not run_dir.is_dir():
        raise FileNotFoundError(run_id)

    summary_path = run_dir / "summary.md"
    incidence_path = run_dir / "incidence_angle_summary.csv"
    frame_path = run_dir / "frame_metrics.csv"
    summary_text = summary_path.read_text(encoding="utf-8") if summary_path.exists() else ""
    incidence_csv = incidence_path.read_text(encoding="utf-8") if incidence_path.exists() else ""
    frame_csv = frame_path.read_text(encoding="utf-8") if frame_path.exists() else ""
    incidence_rows = read_csv_dicts(incidence_path)
    frame_rows = read_csv_dicts(frame_path)
    run_state = metrics_run_status(incidence_rows, summary_text, "入射角响应")
    return {
        "run_id": run_id,
        "path": str(run_dir),
        "summary": summary_text,
        "incidence_csv": incidence_csv,
        "frame_csv": frame_csv,
        "incidence_rows": incidence_rows,
        "summary_rows": incidence_rows,
        "frame_rows": frame_rows,
        "frame_rows_total": len(frame_rows),
        "frame_rows_loaded": len(frame_rows),
        "summary_status": summarize_condition_rows(incidence_rows, "angle_count"),
        "run_status": run_state["run_status"],
        "run_status_note": run_state["run_status_note"],
    }


def tail_log(path, limit=12000):
    if not path:
        return ""
    log_path = Path(path)
    if not log_path.exists():
        return ""
    text = log_path.read_text(encoding="utf-8", errors="replace")
    return text[-limit:]


def latest_log_run(text):
    matches = list(re.finditer(r"(?m)^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\] ", text))
    if not matches:
        return text
    return text[matches[-1].start():]


def slice_until_next_marker(text, start, markers):
    if start < 0:
        return ""
    end_positions = [
        text.find(marker, start + 1)
        for marker in markers
    ]
    end_positions = [position for position in end_positions if position >= 0]
    end = min(end_positions) if end_positions else len(text)
    return text[start:end].strip()


def safe_number(value, parser=float):
    try:
        return parser(str(value).strip())
    except (TypeError, ValueError):
        return None


def range_result_label(status):
    labels = {
        "valid": "已完成",
        "valid_with_warnings": "已完成，有少量异常",
        "valid_with_no_target_frames": "已完成，部分帧未测到目标",
        "valid_with_outliers": "已完成，存在异常误差帧",
        "valid_with_invalid_scan_metadata": "已完成，部分扫描元数据异常",
        "timeout_with_valid_frames": "采集超时，但已有有效目标帧",
        "timeout_with_warnings": "采集超时，且存在异常数据",
        "no_valid_frames": "未测到目标",
        "no_roi_points": "目标区域没有扫描点",
        "gate_rejected": "目标距离不在允许范围",
        "invalid_scan_metadata": "扫描数据格式异常",
        "error_outlier": "误差超过异常阈值",
        "no_target_points": "目标区域没有可用测距点",
        "no_scan_messages": "未收到雷达数据",
        "timeout": "采集超时",
    }
    if not status:
        return "无法判断"
    return labels.get(status, "无法判断")


def parse_range_result_block(text):
    if not text:
        return None

    key_map = {
        "true_distance_m": ("true_distance_m", float),
        "status": ("raw_status", str),
        "requested_frames": ("requested_frames", int),
        "received_frames": ("received_frames", int),
        "valid_frames": ("valid_frames", int),
        "valid_frame_rate": ("valid_frame_rate", float),
        "mean_distance_m": ("mean_distance_m", float),
        "mean_error_m": ("mean_error_m", float),
        "std_error_m": ("std_error_m", float),
        "rmse_m": ("rmse_m", float),
        "p95_abs_error_m": ("p95_abs_error_m", float),
        "p99_abs_error_m": ("p99_abs_error_m", float),
        "notes": ("notes", str),
    }
    parsed = {}
    for raw_line in text.replace("=== 当前距离测试结果 ===", "").splitlines():
        if ":" not in raw_line:
            continue
        key, value = raw_line.split(":", 1)
        key = key.strip()
        value = value.strip()
        if key not in key_map:
            continue
        output_key, parser = key_map[key]
        if parser is str:
            parsed[output_key] = value
            continue
        parsed[output_key] = safe_number(value, parser)

    if not parsed:
        return None

    raw_status = parsed.get("raw_status")
    valid_rate = parsed.get("valid_frame_rate")
    parsed["status_label"] = range_result_label(raw_status)
    parsed["valid_frame_rate_pct"] = valid_rate * 100.0 if valid_rate is not None else None
    return parsed


def parse_near_result_block(text):
    if not text:
        return None

    key_map = {
        "true_distance_m": ("true_distance_m", float),
        "status": ("raw_status", str),
        "pass_distance_point": ("pass_distance_point", str),
        "requested_frames": ("requested_frames", int),
        "received_frames": ("received_frames", int),
        "valid_frames": ("valid_frames", int),
        "valid_frame_rate": ("valid_frame_rate", float),
        "mean_distance_m": ("mean_distance_m", float),
        "mean_error_m": ("mean_error_m", float),
        "std_error_m": ("std_error_m", float),
        "rmse_m": ("rmse_m", float),
        "p95_abs_error_m": ("p95_abs_error_m", float),
        "p99_abs_error_m": ("p99_abs_error_m", float),
        "notes": ("notes", str),
    }
    parsed = {}
    for raw_line in text.replace("=== 当前近距离点测试结果 ===", "").splitlines():
        if ":" not in raw_line:
            continue
        key, value = raw_line.split(":", 1)
        key = key.strip()
        value = value.strip()
        if key not in key_map:
            continue
        output_key, parser = key_map[key]
        if parser is str:
            parsed[output_key] = value
            continue
        parsed[output_key] = safe_number(value, parser)

    if not parsed:
        return None

    raw_status = parsed.get("raw_status")
    valid_rate = parsed.get("valid_frame_rate")
    parsed["status_label"] = range_result_label(raw_status)
    parsed["valid_frame_rate_pct"] = valid_rate * 100.0 if valid_rate is not None else None
    parsed["pass_label"] = "通过" if bool_from_pass_text(parsed.get("pass_distance_point")) else "未通过"
    return parsed


def parse_angle_result_block(text):
    if not text:
        return None

    key_map = {
        "true_angle_deg": ("true_angle_deg", float),
        "status": ("raw_status", str),
        "requested_frames": ("requested_frames", int),
        "received_frames": ("received_frames", int),
        "valid_frames": ("valid_frames", int),
        "valid_frame_rate": ("valid_frame_rate", float),
        "mean_measured_angle_deg": ("mean_measured_angle_deg", float),
        "mean_angle_error_deg": ("mean_angle_error_deg", float),
        "std_angle_error_deg": ("std_angle_error_deg", float),
        "rmse_angle_error_deg": ("rmse_angle_error_deg", float),
        "p95_abs_angle_error_deg": ("p95_abs_angle_error_deg", float),
        "p99_abs_angle_error_deg": ("p99_abs_angle_error_deg", float),
        "notes": ("notes", str),
    }
    parsed = {}
    for raw_line in text.replace("=== 当前角度测试结果 ===", "").splitlines():
        if ":" not in raw_line:
            continue
        key, value = raw_line.split(":", 1)
        key = key.strip()
        value = value.strip()
        if key not in key_map:
            continue
        output_key, parser = key_map[key]
        if parser is str:
            parsed[output_key] = value
            continue
        parsed[output_key] = safe_number(value, parser)

    if not parsed:
        return None

    raw_status = parsed.get("raw_status")
    valid_rate = parsed.get("valid_frame_rate")
    parsed["status_label"] = range_result_label(raw_status)
    parsed["valid_frame_rate_pct"] = valid_rate * 100.0 if valid_rate is not None else None
    return parsed


def parse_light_result_block(text):
    if not text:
        return None

    key_map = {
        "light_label": ("light_label", str),
        "lux": ("lux", float),
        "status": ("raw_status", str),
        "requested_frames": ("requested_frames", int),
        "received_frames": ("received_frames", int),
        "valid_frames": ("valid_frames", int),
        "valid_frame_rate": ("valid_frame_rate", float),
        "no_target_frame_rate": ("no_target_frame_rate", float),
        "error_outlier_frame_rate": ("error_outlier_frame_rate", float),
        "abnormal_frame_rate": ("abnormal_frame_rate", float),
        "mean_distance_m": ("mean_distance_m", float),
        "mean_error_m": ("mean_error_m", float),
        "std_error_m": ("std_error_m", float),
        "rmse_m": ("rmse_m", float),
        "p95_abs_error_m": ("p95_abs_error_m", float),
        "p99_abs_error_m": ("p99_abs_error_m", float),
        "notes": ("notes", str),
    }
    parsed = {}
    for raw_line in text.replace("=== 当前光照条件测试结果 ===", "").splitlines():
        if ":" not in raw_line:
            continue
        key, value = raw_line.split(":", 1)
        key = key.strip()
        value = value.strip()
        if key not in key_map:
            continue
        output_key, parser = key_map[key]
        if parser is str:
            parsed[output_key] = value
            continue
        parsed[output_key] = safe_number(value, parser)

    if not parsed:
        return None

    raw_status = parsed.get("raw_status")
    valid_rate = parsed.get("valid_frame_rate")
    no_target_rate = parsed.get("no_target_frame_rate")
    outlier_rate = parsed.get("error_outlier_frame_rate")
    abnormal_rate = parsed.get("abnormal_frame_rate")
    parsed["status_label"] = range_result_label(raw_status)
    parsed["valid_frame_rate_pct"] = valid_rate * 100.0 if valid_rate is not None else None
    parsed["no_target_frame_rate_pct"] = no_target_rate * 100.0 if no_target_rate is not None else None
    parsed["error_outlier_frame_rate_pct"] = outlier_rate * 100.0 if outlier_rate is not None else None
    parsed["abnormal_frame_rate_pct"] = abnormal_rate * 100.0 if abnormal_rate is not None else None
    return parsed


def parse_target_response_result_block(text, marker, extra_keys=None):
    if not text:
        return None

    key_map = {
        "status": ("raw_status", str),
        "requested_frames": ("requested_frames", int),
        "received_frames": ("received_frames", int),
        "valid_frames": ("valid_frames", int),
        "no_roi_frames": ("no_roi_frames", int),
        "gate_rejected_frames": ("gate_rejected_frames", int),
        "invalid_scan_metadata_frames": ("invalid_scan_metadata_frames", int),
        "valid_frame_rate": ("valid_frame_rate", float),
        "no_target_frame_rate": ("no_target_frame_rate", float),
        "error_outlier_frame_rate": ("error_outlier_frame_rate", float),
        "abnormal_frame_rate": ("abnormal_frame_rate", float),
        "mean_distance_m": ("mean_distance_m", float),
        "mean_error_m": ("mean_error_m", float),
        "std_error_m": ("std_error_m", float),
        "rmse_m": ("rmse_m", float),
        "p95_abs_error_m": ("p95_abs_error_m", float),
        "p99_abs_error_m": ("p99_abs_error_m", float),
        "notes": ("notes", str),
    }
    if extra_keys:
        key_map.update(extra_keys)

    parsed = {}
    for raw_line in text.replace(marker, "").splitlines():
        if ":" not in raw_line:
            continue
        key, value = raw_line.split(":", 1)
        key = key.strip()
        value = value.strip()
        if key not in key_map:
            continue
        output_key, parser = key_map[key]
        if parser is str:
            parsed[output_key] = value
            continue
        parsed[output_key] = safe_number(value, parser)

    if not parsed:
        return None

    raw_status = parsed.get("raw_status")
    valid_rate = parsed.get("valid_frame_rate")
    no_target_rate = parsed.get("no_target_frame_rate")
    outlier_rate = parsed.get("error_outlier_frame_rate")
    abnormal_rate = parsed.get("abnormal_frame_rate")
    parsed["status_label"] = range_result_label(raw_status)
    parsed["valid_frame_rate_pct"] = valid_rate * 100.0 if valid_rate is not None else None
    parsed["no_target_frame_rate_pct"] = no_target_rate * 100.0 if no_target_rate is not None else None
    parsed["error_outlier_frame_rate_pct"] = outlier_rate * 100.0 if outlier_rate is not None else None
    parsed["abnormal_frame_rate_pct"] = abnormal_rate * 100.0 if abnormal_rate is not None else None
    return parsed


def parse_material_result_block(text):
    return parse_target_response_result_block(
        text,
        "=== 当前材料测试结果 ===",
        {
            "material_label": ("material_label", str),
            "material_group": ("material_group", str),
        },
    )


def parse_incidence_result_block(text):
    if not text:
        return None

    parsed = parse_target_response_result_block(text, "=== 当前入射角测试结果 ===")
    angle_match = re.search(
        r"planned/actual_incidence_angle_deg:\s*([0-9.+-]+)\s*/\s*([0-9.+-]+)",
        text,
    )
    if angle_match:
        if parsed is None:
            parsed = {}
        parsed["planned_incidence_angle_deg"] = safe_number(angle_match.group(1), float)
        parsed["actual_incidence_angle_deg"] = safe_number(angle_match.group(2), float)
    return parsed


def range_setup_steps(center_angle=None, half_window=None):
    if center_angle is not None and half_window is not None:
        window_text = f"{center_angle:.1f} deg ± {half_window:.1f} deg"
    else:
        window_text = "正前方识别区域"

    return [
        "保持雷达固定，不要移动。",
        "将目标板放在雷达正前方。",
        "让目标板表面尽量正对雷达。",
        "让目标板中心高度与雷达扫描平面一致。",
        "用卷尺或激光测距仪确认雷达中心到目标板表面的距离。",
        f"清空目标识别区域内的其他障碍物：{window_text}。",
        "摆放完成后等待目标板稳定。",
    ]


def range_operator_message(stage, current_group, total_groups, target_distance):
    group_text = (
        f"第 {current_group}/{total_groups} 组"
        if current_group and total_groups
        else "当前距离点"
    )
    distance_text = (
        f"{target_distance:.3f} m"
        if target_distance is not None
        else "当前目标距离"
    )

    if stage == "waiting_for_setup":
        return f"{group_text}：请把目标板放到 {distance_text}，确认稳定后点击“开始采集本组”。"
    if stage == "collecting":
        return f"{group_text}正在采集，请保持雷达和目标板不动。"
    if stage == "distance_finished":
        return "上一组采集已完成，等待进入下一组。"
    if stage == "finished":
        return "测距流程已完成，可以查看右侧报告。"
    return "正在准备测距流程，请稍候。"


def near_setup_steps(center_angle=None, half_window=None):
    if center_angle is not None and half_window is not None:
        window_text = f"{center_angle:.1f} deg ± {half_window:.1f} deg"
    else:
        window_text = "正前方识别区域"
    return [
        "保持雷达固定，不要移动。",
        "将目标板放在雷达正前方。",
        "用卷尺或激光测距仪确认雷达中心到目标板表面的距离。",
        "近距离摆放时不要让目标板碰到雷达外壳或安装结构。",
        f"清空目标识别区域内的其他障碍物：{window_text}。",
        "摆放完成后等待目标板稳定。",
    ]


def near_operator_message(stage, current_group, total_groups, target_distance):
    group_text = (
        f"第 {current_group}/{total_groups} 组"
        if current_group and total_groups
        else "当前距离点"
    )
    distance_text = (
        f"{target_distance:.3f} m"
        if target_distance is not None
        else "当前目标距离"
    )
    if stage == "waiting_for_setup":
        return f"{group_text}：请把目标板放到 {distance_text}，确认稳定后点击“开始采集本组”。"
    if stage == "collecting":
        return f"{group_text}正在采集，请保持近距离目标板和雷达不动。"
    if stage == "distance_finished":
        return "上一组采集已完成，等待进入下一组。"
    if stage == "finished":
        return "近距离盲区流程已完成，可以查看右侧报告。"
    return "正在准备近距离盲区流程，请稍候。"


def angle_setup_steps(target_angle=None, target_distance=None, half_window=None):
    if target_angle is not None and half_window is not None:
        window_text = f"{target_angle:.1f} deg ± {half_window:.1f} deg"
    else:
        window_text = "当前角度识别区域"
    distance_text = f"{target_distance:.3f} m" if target_distance is not None else "设定目标距离"
    return [
        "保持雷达固定，不要移动。",
        "将目标板中心放到页面提示的方位角方向。",
        f"让目标板到雷达中心的距离保持为 {distance_text}。",
        "让目标板中心高度与雷达扫描平面一致。",
        "目标板表面尽量朝向雷达，减少边缘误差。",
        f"清空目标识别区域内的其他障碍物：{window_text}。",
        "摆放完成后等待目标板稳定。",
    ]


def angle_operator_message(stage, current_group, total_groups, target_angle, target_distance):
    group_text = (
        f"第 {current_group}/{total_groups} 组"
        if current_group and total_groups
        else "当前角度点"
    )
    angle_text = (
        f"{target_angle:.1f} deg"
        if target_angle is not None
        else "当前目标角度"
    )
    distance_text = (
        f"{target_distance:.3f} m"
        if target_distance is not None
        else "设定距离"
    )
    if stage == "waiting_for_setup":
        return f"{group_text}：请把目标板放到 {angle_text}，距离保持 {distance_text}，稳定后点击“开始采集本组”。"
    if stage == "collecting":
        return f"{group_text}正在采集，请保持目标板角度、距离和雷达不动。"
    if stage == "distance_finished":
        return "上一组采集已完成，等待进入下一组。"
    if stage == "finished":
        return "角度准确性流程已完成，可以查看右侧报告。"
    return "正在准备角度准确性流程，请稍候。"


def light_setup_steps(target_distance=None, center_angle=None, half_window=None, light_label=None, lux_value=None):
    distance_text = f"{target_distance:.3f} m" if target_distance is not None else "设定距离"
    angle_text = f"{center_angle:.1f} deg" if center_angle is not None else "正前方"
    window_text = (
        f"{center_angle:.1f} deg ± {half_window:.1f} deg"
        if center_angle is not None and half_window is not None
        else "目标识别区域"
    )
    light_text = (
        f"{light_label}，照度计读数 {lux_value:.1f} lux"
        if light_label and lux_value is not None
        else "当前光照条件"
    )
    return [
        "保持雷达固定，不要移动。",
        "保持目标板位置不变，只调整光照条件。",
        f"目标板距离雷达中心保持为 {distance_text}。",
        f"目标板中心方向保持在 {angle_text}。",
        f"调节到本组光照：{light_text}。",
        "把照度计探头放在目标板附近，待读数稳定后再记录。",
        f"清空目标识别区域内的其他障碍物：{window_text}。",
        "光照和目标均稳定后，再开始采集。",
    ]


def light_operator_message(stage, current_group, total_groups, light_label, lux_value):
    group_text = (
        f"第 {current_group}/{total_groups} 组"
        if current_group and total_groups
        else "当前光照组"
    )
    light_text = (
        f"{light_label}，{lux_value:.1f} lux"
        if light_label and lux_value is not None
        else "当前光照"
    )
    if stage == "waiting_for_setup":
        return f"{group_text}：请调节到 {light_text}，确认目标板未移动后点击“开始采集本组”。"
    if stage == "collecting":
        return f"{group_text}正在采集，请保持光照、雷达和目标板不变。"
    if stage == "distance_finished":
        return "上一组光照采集已完成，等待进入下一组。"
    if stage == "finished":
        return "光照鲁棒性流程已完成，可以查看右侧报告。"
    return "正在准备光照鲁棒性流程，请稍候。"


def material_setup_steps(
    material_label=None,
    material_group=None,
    sample_id=None,
    surface_condition=None,
    target_distance=None,
    actual_incidence=None,
    center_angle=None,
    half_window=None,
):
    material_text = material_label or "当前材料"
    distance_text = f"{target_distance:.3f} m" if target_distance is not None else "设定距离"
    incidence_text = f"{actual_incidence:.1f} deg" if actual_incidence is not None else "设定入射角"
    window_text = (
        f"{center_angle:.1f} deg ± {half_window:.1f} deg"
        if center_angle is not None and half_window is not None
        else "目标识别区域"
    )
    return [
        "保持雷达、目标板位置和目标方向不变。",
        f"更换为 {material_text}。",
        f"目标表面到雷达中心的距离保持为 {distance_text}。",
        f"目标板表面倾斜程度保持为 {incidence_text}；0 度表示正对雷达，角度越大表示越斜。",
        "透明或强反光材料应确认后方背景稳定，不要临时移动背景物。",
        f"清空目标识别区域内的其他障碍物：{window_text}。",
        "材料、目标和背景都稳定后，再开始采集。",
    ]


def material_operator_message(stage, current_group, total_groups, material_label, target_distance):
    group_text = (
        f"第 {current_group}/{total_groups} 组"
        if current_group and total_groups
        else "当前材料组"
    )
    material_text = material_label or "当前材料"
    distance_text = f"{target_distance:.3f} m" if target_distance is not None else "设定距离"
    if stage == "waiting_for_setup":
        return f"{group_text}：请更换为 {material_text}，目标距离保持 {distance_text}，稳定后点击“开始采集本组”。"
    if stage == "collecting":
        return f"{group_text}正在采集，请保持材料、雷达、目标距离和背景不变。"
    if stage == "distance_finished":
        return "上一组材料采集已完成，等待进入下一组。"
    if stage == "finished":
        return "材质响应流程已完成，可以查看右侧报告。"
    return "正在准备材质响应流程，请稍候。"


def incidence_setup_steps(
    material_label=None,
    planned_angle=None,
    actual_angle=None,
    target_distance=None,
    center_angle=None,
    half_window=None,
):
    material_text = material_label or "当前材料"
    planned_text = f"{planned_angle:.1f} deg" if planned_angle is not None else "目标角度"
    distance_text = f"{target_distance:.3f} m" if target_distance is not None else "设定距离"
    center_text = f"{center_angle:.1f} deg" if center_angle is not None else "设定中心方向"
    window_text = (
        f"{center_angle:.1f} deg ± {half_window:.1f} deg"
        if center_angle is not None and half_window is not None
        else "目标识别区域"
    )
    return [
        f"保持同一目标材料：{material_text}。",
        f"请将目标板调整到 {planned_text}。",
        "0 度表示目标板正对雷达；角度越大，目标板越斜。",
        "以目标板中心为参考旋转目标板，尽量不要改变目标中心位置。",
        f"目标板中心方向保持在 {center_text}，目标距离保持为 {distance_text}。",
        "目标板中心高度应与雷达扫描平面一致。",
        f"清空目标识别区域内的其他障碍物：{window_text}。",
        "角度、距离和目标板都稳定后，再开始采集。",
    ]


def incidence_operator_message(stage, current_group, total_groups, planned_angle, actual_angle, target_distance):
    group_text = (
        f"第 {current_group}/{total_groups} 组"
        if current_group and total_groups
        else "当前入射角组"
    )
    planned_text = f"{planned_angle:.1f} deg" if planned_angle is not None else "目标角度"
    distance_text = f"{target_distance:.3f} m" if target_distance is not None else "设定距离"
    if stage == "waiting_for_setup":
        return f"{group_text}：请将目标板调整到 {planned_text}，距离保持 {distance_text}，稳定后点击“开始采集本组”。"
    if stage == "collecting":
        return f"{group_text}正在采集，请保持入射角、目标距离、目标中心位置和雷达不变。"
    if stage == "distance_finished":
        return "上一组入射角采集已完成，等待进入下一组。"
    if stage == "finished":
        return "入射角响应流程已完成，可以查看右侧报告。"
    return "正在准备入射角响应流程，请稍候。"


def range_log_state(path):
    text = tail_log(path, limit=30000)
    if not text:
        return {
            "stage": "idle",
            "prompt_text": "",
            "last_result_text": "",
            "last_result": None,
            "current_group": None,
            "total_groups": None,
            "target_distance_m": None,
            "center_angle_deg": None,
            "half_angle_window_deg": None,
            "setup_steps": range_setup_steps(),
            "operator_message": "尚未开始测距流程。",
            "result_dir": None,
        }

    segment = latest_log_run(text)
    prompt_pos = segment.rfind("=== 场景设置提示 ===")
    collect_pos = segment.rfind("开始采集第")
    result_pos = segment.rfind("=== 当前距离测试结果 ===")
    finish_pos = segment.rfind("=== 测试结束 ===")

    if finish_pos > max(prompt_pos, collect_pos, result_pos):
        stage = "finished"
    elif prompt_pos > max(collect_pos, result_pos):
        stage = "waiting_for_setup"
    elif collect_pos > max(prompt_pos, result_pos):
        stage = "collecting"
    elif result_pos >= 0:
        stage = "distance_finished"
    else:
        stage = "starting"

    group_matches = list(re.finditer(r"当前测试组:\s*(\d+)/(\d+)", segment))
    current_group = int(group_matches[-1].group(1)) if group_matches else None
    total_groups = int(group_matches[-1].group(2)) if group_matches else None

    distance_matches = list(re.finditer(r"请将目标板设置到距离:\s*([0-9.]+)\s*m", segment))
    target_distance = float(distance_matches[-1].group(1)) if distance_matches else None

    collect_matches = list(re.finditer(r"开始采集第\s*(\d+)\s*组，真实距离\s*([0-9.]+)\s*m", segment))
    if stage == "collecting" and collect_matches:
        current_group = int(collect_matches[-1].group(1))
        target_distance = float(collect_matches[-1].group(2))

    result_dir_match = re.search(r"结果将保存到:\s*(.+)", segment)
    result_dir = result_dir_match.group(1).strip() if result_dir_match else None

    angle_match = re.search(r"目标角度窗口:\s*([0-9.+-]+)\s*deg\s*±\s*([0-9.+-]+)\s*deg", segment)
    center_angle = float(angle_match.group(1)) if angle_match else None
    half_angle = float(angle_match.group(2)) if angle_match else None

    prompt_text = ""
    if prompt_pos >= 0:
        prompt_text = slice_until_next_marker(
            segment,
            prompt_pos,
            ["等待目标稳定:", "开始采集第", "=== 当前距离测试结果 ===", "=== 测试结束 ==="],
        )

    last_result_text = ""
    if result_pos >= 0:
        last_result_text = slice_until_next_marker(
            segment,
            result_pos,
            ["=== 场景设置提示 ===", "=== 测试结束 ==="],
        )

    last_result = parse_range_result_block(last_result_text)
    return {
        "stage": stage,
        "prompt_text": prompt_text,
        "last_result_text": last_result_text,
        "last_result": last_result,
        "current_group": current_group,
        "total_groups": total_groups,
        "target_distance_m": target_distance,
        "center_angle_deg": center_angle,
        "half_angle_window_deg": half_angle,
        "setup_steps": range_setup_steps(center_angle, half_angle),
        "operator_message": range_operator_message(stage, current_group, total_groups, target_distance),
        "result_dir": result_dir,
    }


def near_log_state(path):
    text = tail_log(path, limit=30000)
    if not text:
        return {
            "stage": "idle",
            "prompt_text": "",
            "last_result_text": "",
            "last_result": None,
            "current_group": None,
            "total_groups": None,
            "target_distance_m": None,
            "center_angle_deg": None,
            "half_angle_window_deg": None,
            "setup_steps": near_setup_steps(),
            "operator_message": "尚未开始近距离盲区流程。",
            "result_dir": None,
        }

    segment = latest_log_run(text)
    prompt_pos = segment.rfind("=== 场景设置提示 ===")
    collect_pos = segment.rfind("开始采集第")
    result_pos = segment.rfind("=== 当前近距离点测试结果 ===")
    final_pos = segment.rfind("=== 近距离盲区判定结果 ===")
    finish_pos = segment.rfind("=== 测试结束 ===")

    if finish_pos > max(prompt_pos, collect_pos, result_pos, final_pos):
        stage = "finished"
    elif prompt_pos > max(collect_pos, result_pos, final_pos):
        stage = "waiting_for_setup"
    elif collect_pos > max(prompt_pos, result_pos, final_pos):
        stage = "collecting"
    elif result_pos >= 0:
        stage = "distance_finished"
    else:
        stage = "starting"

    group_matches = list(re.finditer(r"当前测试组:\s*(\d+)/(\d+)", segment))
    current_group = int(group_matches[-1].group(1)) if group_matches else None
    total_groups = int(group_matches[-1].group(2)) if group_matches else None

    distance_matches = list(re.finditer(r"请将目标板设置到距离:\s*([0-9.]+)\s*m", segment))
    target_distance = float(distance_matches[-1].group(1)) if distance_matches else None

    collect_matches = list(re.finditer(r"开始采集第\s*(\d+)\s*组，真实距离\s*([0-9.]+)\s*m", segment))
    if stage == "collecting" and collect_matches:
        current_group = int(collect_matches[-1].group(1))
        target_distance = float(collect_matches[-1].group(2))

    result_dir_match = re.search(r"结果将保存到:\s*(.+)", segment)
    result_dir = result_dir_match.group(1).strip() if result_dir_match else None

    angle_match = re.search(r"目标角度窗口:\s*([0-9.+-]+)\s*deg\s*±\s*([0-9.+-]+)\s*deg", segment)
    center_angle = float(angle_match.group(1)) if angle_match else None
    half_angle = float(angle_match.group(2)) if angle_match else None

    prompt_text = ""
    if prompt_pos >= 0:
        prompt_text = slice_until_next_marker(
            segment,
            prompt_pos,
            ["等待目标稳定:", "开始采集第", "=== 当前近距离点测试结果 ===", "=== 近距离盲区判定结果 ===", "=== 测试结束 ==="],
        )

    last_result_text = ""
    if result_pos >= 0:
        last_result_text = slice_until_next_marker(
            segment,
            result_pos,
            ["=== 场景设置提示 ===", "=== 近距离盲区判定结果 ===", "=== 测试结束 ==="],
        )

    last_result = parse_near_result_block(last_result_text)
    return {
        "stage": stage,
        "prompt_text": prompt_text,
        "last_result_text": last_result_text,
        "last_result": last_result,
        "current_group": current_group,
        "total_groups": total_groups,
        "target_distance_m": target_distance,
        "center_angle_deg": center_angle,
        "half_angle_window_deg": half_angle,
        "setup_steps": near_setup_steps(center_angle, half_angle),
        "operator_message": near_operator_message(stage, current_group, total_groups, target_distance),
        "result_dir": result_dir,
    }


def angle_log_state(path):
    text = tail_log(path, limit=30000)
    if not text:
        return {
            "stage": "idle",
            "prompt_text": "",
            "last_result_text": "",
            "last_result": None,
            "current_group": None,
            "total_groups": None,
            "target_angle_deg": None,
            "target_distance_m": None,
            "half_angle_window_deg": None,
            "setup_steps": angle_setup_steps(),
            "operator_message": "尚未开始角度准确性流程。",
            "result_dir": None,
        }

    segment = latest_log_run(text)
    prompt_pos = segment.rfind("=== 场景设置提示 ===")
    collect_pos = segment.rfind("开始采集第")
    result_pos = segment.rfind("=== 当前角度测试结果 ===")
    finish_pos = segment.rfind("=== 测试结束 ===")

    if finish_pos > max(prompt_pos, collect_pos, result_pos):
        stage = "finished"
    elif prompt_pos > max(collect_pos, result_pos):
        stage = "waiting_for_setup"
    elif collect_pos > max(prompt_pos, result_pos):
        stage = "collecting"
    elif result_pos >= 0:
        stage = "distance_finished"
    else:
        stage = "starting"

    group_matches = list(re.finditer(r"当前测试组:\s*(\d+)/(\d+)", segment))
    current_group = int(group_matches[-1].group(1)) if group_matches else None
    total_groups = int(group_matches[-1].group(2)) if group_matches else None

    angle_matches = list(re.finditer(r"请将目标板设置到方位角:\s*([0-9.+-]+)\s*deg", segment))
    target_angle = float(angle_matches[-1].group(1)) if angle_matches else None

    target_distance_matches = list(re.finditer(r"(?:请保持目标距离|目标距离):\s*([0-9.]+)\s*m", segment))
    target_distance = float(target_distance_matches[-1].group(1)) if target_distance_matches else None

    collect_matches = list(re.finditer(r"开始采集第\s*(\d+)\s*组，真实角度\s*([0-9.+-]+)\s*deg", segment))
    if stage == "collecting" and collect_matches:
        current_group = int(collect_matches[-1].group(1))
        target_angle = float(collect_matches[-1].group(2))

    result_dir_match = re.search(r"结果将保存到:\s*(.+)", segment)
    result_dir = result_dir_match.group(1).strip() if result_dir_match else None

    window_match = re.search(r"角度搜索窗口:\s*真实角度\s*±\s*([0-9.+-]+)\s*deg", segment)
    half_angle = float(window_match.group(1)) if window_match else None

    prompt_text = ""
    if prompt_pos >= 0:
        prompt_text = slice_until_next_marker(
            segment,
            prompt_pos,
            ["等待目标稳定:", "开始采集第", "=== 当前角度测试结果 ===", "=== 测试结束 ==="],
        )

    last_result_text = ""
    if result_pos >= 0:
        last_result_text = slice_until_next_marker(
            segment,
            result_pos,
            ["=== 场景设置提示 ===", "=== 测试结束 ==="],
        )

    last_result = parse_angle_result_block(last_result_text)
    return {
        "stage": stage,
        "prompt_text": prompt_text,
        "last_result_text": last_result_text,
        "last_result": last_result,
        "current_group": current_group,
        "total_groups": total_groups,
        "target_angle_deg": target_angle,
        "target_distance_m": target_distance,
        "half_angle_window_deg": half_angle,
        "setup_steps": angle_setup_steps(target_angle, target_distance, half_angle),
        "operator_message": angle_operator_message(stage, current_group, total_groups, target_angle, target_distance),
        "result_dir": result_dir,
    }


def light_log_state(path):
    text = tail_log(path, limit=30000)
    if not text:
        return {
            "stage": "idle",
            "prompt_text": "",
            "last_result_text": "",
            "last_result": None,
            "current_group": None,
            "total_groups": None,
            "light_label": None,
            "lux": None,
            "target_distance_m": None,
            "center_angle_deg": None,
            "half_angle_window_deg": None,
            "setup_steps": light_setup_steps(),
            "operator_message": "尚未开始光照鲁棒性流程。",
            "result_dir": None,
        }

    segment = latest_log_run(text)
    prompt_pos = segment.rfind("=== 光照条件设置提示 ===")
    collect_pos = segment.rfind("开始采集第")
    result_pos = segment.rfind("=== 当前光照条件测试结果 ===")
    finish_pos = segment.rfind("=== 测试结束 ===")

    if finish_pos > max(prompt_pos, collect_pos, result_pos):
        stage = "finished"
    elif prompt_pos > max(collect_pos, result_pos):
        stage = "waiting_for_setup"
    elif collect_pos > max(prompt_pos, result_pos):
        stage = "collecting"
    elif result_pos >= 0:
        stage = "distance_finished"
    else:
        stage = "starting"

    group_matches = list(re.finditer(r"当前测试组:\s*(\d+)/(\d+)", segment))
    current_group = int(group_matches[-1].group(1)) if group_matches else None
    total_groups = int(group_matches[-1].group(2)) if group_matches else None

    label_matches = list(re.finditer(r"光照标签:\s*(.+)", segment))
    light_label = label_matches[-1].group(1).strip() if label_matches else None
    lux_matches = list(re.finditer(r"目标照度计读数:\s*([0-9.]+)\s*lux", segment))
    lux_value = float(lux_matches[-1].group(1)) if lux_matches else None

    collect_matches = list(re.finditer(r"开始采集第\s*(\d+)\s*组，(.+?)=([0-9.]+)\s*lux", segment))
    if stage == "collecting" and collect_matches:
        current_group = int(collect_matches[-1].group(1))
        light_label = collect_matches[-1].group(2).strip()
        lux_value = float(collect_matches[-1].group(3))

    target_distance_matches = list(re.finditer(r"目标板距离保持为:\s*([0-9.]+)\s*m", segment))
    target_distance = float(target_distance_matches[-1].group(1)) if target_distance_matches else None

    center_matches = list(re.finditer(r"目标板中心方向保持为:\s*([0-9.+-]+)\s*deg", segment))
    center_angle = float(center_matches[-1].group(1)) if center_matches else None

    window_matches = list(re.finditer(r"([0-9.+-]+)\s*deg\s*±\s*([0-9.+-]+)\s*deg", segment))
    if window_matches:
        center_angle = float(window_matches[-1].group(1))
        half_angle = float(window_matches[-1].group(2))
    else:
        half_angle = None

    result_dir_match = re.search(r"结果将保存到:\s*(.+)", segment)
    result_dir = result_dir_match.group(1).strip() if result_dir_match else None

    prompt_text = ""
    if prompt_pos >= 0:
        prompt_text = slice_until_next_marker(
            segment,
            prompt_pos,
            ["等待光照和目标稳定:", "开始采集第", "=== 当前光照条件测试结果 ===", "=== 测试结束 ==="],
        )

    last_result_text = ""
    if result_pos >= 0:
        last_result_text = slice_until_next_marker(
            segment,
            result_pos,
            ["=== 光照条件设置提示 ===", "=== 测试结束 ==="],
        )

    last_result = parse_light_result_block(last_result_text)
    return {
        "stage": stage,
        "prompt_text": prompt_text,
        "last_result_text": last_result_text,
        "last_result": last_result,
        "current_group": current_group,
        "total_groups": total_groups,
        "light_label": light_label,
        "lux": lux_value,
        "target_distance_m": target_distance,
        "center_angle_deg": center_angle,
        "half_angle_window_deg": half_angle,
        "setup_steps": light_setup_steps(target_distance, center_angle, half_angle, light_label, lux_value),
        "operator_message": light_operator_message(stage, current_group, total_groups, light_label, lux_value),
        "result_dir": result_dir,
    }


def material_log_state(path):
    text = tail_log(path, limit=30000)
    if not text:
        return {
            "stage": "idle",
            "prompt_text": "",
            "last_result_text": "",
            "last_result": None,
            "current_group": None,
            "total_groups": None,
            "material_label": None,
            "material_group": None,
            "material_sample_id": None,
            "surface_condition": None,
            "target_distance_m": None,
            "actual_incidence_angle_deg": None,
            "center_angle_deg": None,
            "half_angle_window_deg": None,
            "setup_steps": material_setup_steps(),
            "operator_message": "尚未开始材质响应流程。",
            "result_dir": None,
        }

    segment = latest_log_run(text)
    prompt_pos = segment.rfind("=== 材料设置提示 ===")
    collect_pos = segment.rfind("开始采集第")
    result_pos = segment.rfind("=== 当前材料测试结果 ===")
    finish_pos = segment.rfind("=== 测试结束 ===")

    if finish_pos > max(prompt_pos, collect_pos, result_pos):
        stage = "finished"
    elif prompt_pos > max(collect_pos, result_pos):
        stage = "waiting_for_setup"
    elif collect_pos > max(prompt_pos, result_pos):
        stage = "collecting"
    elif result_pos >= 0:
        stage = "distance_finished"
    else:
        stage = "starting"

    group_matches = list(re.finditer(r"当前测试组:\s*(\d+)/(\d+)", segment))
    current_group = int(group_matches[-1].group(1)) if group_matches else None
    total_groups = int(group_matches[-1].group(2)) if group_matches else None

    material_matches = list(re.finditer(r"材料标签:\s*(.+)", segment))
    material_label = material_matches[-1].group(1).strip() if material_matches else None
    group_label_matches = list(re.finditer(r"材料类别:\s*(.+)", segment))
    material_group = group_label_matches[-1].group(1).strip() if group_label_matches else None
    sample_matches = list(re.finditer(r"样件编号:\s*(.+)", segment))
    sample_id = sample_matches[-1].group(1).strip() if sample_matches else None
    surface_matches = list(re.finditer(r"表面状态:\s*(.+)", segment))
    surface_condition = surface_matches[-1].group(1).strip() if surface_matches else None

    collect_matches = list(re.finditer(r"开始采集第\s*(\d+)\s*组，\s*材料\s*(.+?)\.\.\.", segment))
    if stage == "collecting" and collect_matches:
        current_group = int(collect_matches[-1].group(1))
        material_label = collect_matches[-1].group(2).strip()

    target_distance_matches = list(re.finditer(r"目标表面实测距离保持为:\s*([0-9.]+)\s*m", segment))
    target_distance = float(target_distance_matches[-1].group(1)) if target_distance_matches else None

    incidence_matches = list(re.finditer(r"目标表面实测入射角保持为:\s*([0-9.+-]+)\s*deg", segment))
    actual_incidence = float(incidence_matches[-1].group(1)) if incidence_matches else None

    center_matches = list(re.finditer(r"目标中心方向保持为:\s*([0-9.+-]+)\s*deg", segment))
    center_angle = float(center_matches[-1].group(1)) if center_matches else None

    window_matches = list(re.finditer(r"([0-9.+-]+)\s*deg\s*±\s*([0-9.+-]+)\s*deg", segment))
    if window_matches:
        center_angle = float(window_matches[-1].group(1))
        half_angle = float(window_matches[-1].group(2))
    else:
        half_angle = None

    result_dir_match = re.search(r"结果将保存到:\s*(.+)", segment)
    result_dir = result_dir_match.group(1).strip() if result_dir_match else None

    prompt_text = ""
    if prompt_pos >= 0:
        prompt_text = slice_until_next_marker(
            segment,
            prompt_pos,
            ["等待材料和目标稳定:", "开始采集第", "=== 当前材料测试结果 ===", "=== 测试结束 ==="],
        )

    last_result_text = ""
    if result_pos >= 0:
        last_result_text = slice_until_next_marker(
            segment,
            result_pos,
            ["=== 材料设置提示 ===", "=== 测试结束 ==="],
        )

    last_result = parse_material_result_block(last_result_text)
    if last_result:
        last_result.setdefault("target_distance_m", target_distance)
        last_result.setdefault("actual_target_distance_m", target_distance)
        last_result.setdefault("actual_incidence_angle_deg", actual_incidence)
        last_result.setdefault("actual_geometry_source", "configured_values")
    return {
        "stage": stage,
        "prompt_text": prompt_text,
        "last_result_text": last_result_text,
        "last_result": last_result,
        "current_group": current_group,
        "total_groups": total_groups,
        "material_label": material_label,
        "material_group": material_group,
        "material_sample_id": sample_id,
        "surface_condition": surface_condition,
        "target_distance_m": target_distance,
        "actual_incidence_angle_deg": actual_incidence,
        "center_angle_deg": center_angle,
        "half_angle_window_deg": half_angle,
        "setup_steps": material_setup_steps(
            material_label,
            material_group,
            sample_id,
            surface_condition,
            target_distance,
            actual_incidence,
            center_angle,
            half_angle,
        ),
        "operator_message": material_operator_message(stage, current_group, total_groups, material_label, target_distance),
        "result_dir": result_dir,
    }


def incidence_log_state(path):
    text = tail_log(path, limit=30000)
    if not text:
        return {
            "stage": "idle",
            "prompt_text": "",
            "last_result_text": "",
            "last_result": None,
            "current_group": None,
            "total_groups": None,
            "material_label": None,
            "planned_incidence_angle_deg": None,
            "actual_incidence_angle_deg": None,
            "target_distance_m": None,
            "center_angle_deg": None,
            "half_angle_window_deg": None,
            "setup_steps": incidence_setup_steps(),
            "operator_message": "尚未开始入射角响应流程。",
            "result_dir": None,
        }

    segment = latest_log_run(text)
    prompt_pos = segment.rfind("=== 入射角设置提示 ===")
    collect_pos = segment.rfind("开始采集第")
    result_pos = segment.rfind("=== 当前入射角测试结果 ===")
    finish_pos = segment.rfind("=== 测试结束 ===")

    if finish_pos > max(prompt_pos, collect_pos, result_pos):
        stage = "finished"
    elif prompt_pos > max(collect_pos, result_pos):
        stage = "waiting_for_setup"
    elif collect_pos > max(prompt_pos, result_pos):
        stage = "collecting"
    elif result_pos >= 0:
        stage = "distance_finished"
    else:
        stage = "starting"

    group_matches = list(re.finditer(r"当前测试组:\s*(\d+)/(\d+)", segment))
    current_group = int(group_matches[-1].group(1)) if group_matches else None
    total_groups = int(group_matches[-1].group(2)) if group_matches else None

    material_matches = list(re.finditer(r"材料标签:\s*(.+)", segment))
    material_label = material_matches[-1].group(1).strip() if material_matches else None

    angle_matches = list(re.finditer(r"计划/实测入射角:\s*([0-9.+-]+)\s*/\s*([0-9.+-]+)\s*deg", segment))
    planned_angle = float(angle_matches[-1].group(1)) if angle_matches else None
    actual_angle = float(angle_matches[-1].group(2)) if angle_matches else None

    collect_matches = list(re.finditer(r"开始采集第\s*(\d+)\s*组，\s*入射角\s*([0-9.+-]+)\s*deg", segment))
    if stage == "collecting" and collect_matches:
        current_group = int(collect_matches[-1].group(1))
        actual_angle = float(collect_matches[-1].group(2))

    target_distance_matches = list(re.finditer(r"实测目标距离:\s*([0-9.]+)\s*m", segment))
    target_distance = float(target_distance_matches[-1].group(1)) if target_distance_matches else None

    center_matches = list(re.finditer(r"中心角:\s*([0-9.+-]+)\s*deg", segment))
    center_angle = float(center_matches[-1].group(1)) if center_matches else None

    half_matches = list(re.finditer(r"中心角\s*±\s*([0-9.+-]+)\s*deg", segment))
    half_angle = float(half_matches[-1].group(1)) if half_matches else None

    result_dir_match = re.search(r"结果将保存到:\s*(.+)", segment)
    result_dir = result_dir_match.group(1).strip() if result_dir_match else None

    prompt_text = ""
    if prompt_pos >= 0:
        prompt_text = slice_until_next_marker(
            segment,
            prompt_pos,
            ["等待目标角度和距离稳定:", "开始采集第", "=== 当前入射角测试结果 ===", "=== 测试结束 ==="],
        )

    last_result_text = ""
    if result_pos >= 0:
        last_result_text = slice_until_next_marker(
            segment,
            result_pos,
            ["=== 入射角设置提示 ===", "=== 测试结束 ==="],
        )

    last_result = parse_incidence_result_block(last_result_text)
    if last_result:
        planned_angle = last_result.get("planned_incidence_angle_deg", planned_angle)
        actual_angle = last_result.get("actual_incidence_angle_deg", actual_angle)
        last_result.setdefault("target_distance_m", target_distance)
        last_result.setdefault("actual_target_distance_m", target_distance)
        last_result.setdefault("actual_geometry_source", "configured_values")

    return {
        "stage": stage,
        "prompt_text": prompt_text,
        "last_result_text": last_result_text,
        "last_result": last_result,
        "current_group": current_group,
        "total_groups": total_groups,
        "material_label": material_label,
        "planned_incidence_angle_deg": planned_angle,
        "actual_incidence_angle_deg": actual_angle,
        "target_distance_m": target_distance,
        "center_angle_deg": center_angle,
        "half_angle_window_deg": half_angle,
        "setup_steps": incidence_setup_steps(material_label, planned_angle, actual_angle, target_distance, center_angle, half_angle),
        "operator_message": incidence_operator_message(stage, current_group, total_groups, planned_angle, actual_angle, target_distance),
        "result_dir": result_dir,
    }


def deskew_log_state(path):
    text = tail_log(path, limit=30000)
    if not text:
        return {
            "stage": "idle",
            "operator_message": "尚未开始运动畸变与去畸变测试。",
            "result_dir": None,
        }

    segment = latest_log_run(text)
    result_dir_match = re.search(r"结果将保存到:\s*(.+)", segment)
    result_dir = result_dir_match.group(1).strip() if result_dir_match else None

    if "=== 运动畸变去畸变测试完成 ===" in segment:
        stage = "finished"
        message = "测试已完成。可以在下方选择最新结果，查看去畸变前后对比和逐帧指标。"
    elif "请从静止开始执行当前运动工况" in segment and "received_scan_frames:" not in segment:
        stage = "waiting_for_motion"
        message = "静止初始化已完成。准备好运动工况后，点击“开始运动采集”。"
    elif "请保持机器人完全静止" in segment and "=== 静止 IMU 均值 ===" not in segment:
        stage = "waiting_for_static"
        message = "请让机器人保持完全静止，然后点击“机器人已静止，开始初始化”。"
    elif "等待开始采集:" in segment or "=== 静止 IMU 均值 ===" in segment:
        stage = "collecting"
        message = "正在采集运动过程数据，请按测试方案运动机器人并保持雷达、IMU 正常发布。"
    else:
        stage = "starting"
        message = "去畸变测试正在准备，请等待页面提示。"

    return {
        "stage": stage,
        "operator_message": message,
        "result_dir": result_dir,
    }


def status_payload():
    data_link = process_info("data_link_check")
    range_accuracy = process_info("range_accuracy")
    near_blind_zone = process_info("near_blind_zone")
    angle_accuracy = process_info("angle_accuracy")
    light_robustness = process_info("light_robustness")
    material_response = process_info("material_response")
    incidence_angle = process_info("incidence_angle")
    motion_deskew = process_info("motion_distortion_deskew")
    range_accuracy["log_state"] = range_log_state(range_accuracy.get("log_path"))
    near_blind_zone["log_state"] = near_log_state(near_blind_zone.get("log_path"))
    angle_accuracy["log_state"] = angle_log_state(angle_accuracy.get("log_path"))
    light_robustness["log_state"] = light_log_state(light_robustness.get("log_path"))
    material_response["log_state"] = material_log_state(material_response.get("log_path"))
    incidence_angle["log_state"] = incidence_log_state(incidence_angle.get("log_path"))
    motion_deskew["log_state"] = deskew_log_state(motion_deskew.get("log_path"))
    latest_data_link_report = None
    latest_range_report = None
    latest_near_report = None
    latest_angle_report = None
    latest_light_report = None
    latest_material_report = None
    latest_incidence_report = None
    latest_deskew_report = None
    if data_link["started_at"]:
        latest_data_link_report = latest_report_after(data_link["started_at"])
    if range_accuracy["started_at"]:
        latest_range_report = latest_range_report_after(range_accuracy["started_at"])
    if near_blind_zone["started_at"]:
        latest_near_report = latest_near_report_after(near_blind_zone["started_at"])
    if angle_accuracy["started_at"]:
        latest_angle_report = latest_angle_report_after(angle_accuracy["started_at"])
    if light_robustness["started_at"]:
        latest_light_report = latest_light_report_after(light_robustness["started_at"])
    if material_response["started_at"]:
        latest_material_report = latest_material_report_after(material_response["started_at"])
    if incidence_angle["started_at"]:
        latest_incidence_report = latest_incidence_report_after(incidence_angle["started_at"])
    if motion_deskew["started_at"]:
        latest_deskew_report = latest_deskew_report_after(motion_deskew["started_at"])

    return {
        "workspace": str(WORKSPACE_ROOT),
        "ros_setup_exists": Path("/opt/ros/humble/setup.bash").exists(),
        "install_setup_exists": (WORKSPACE_ROOT / "install" / "setup.bash").exists(),
        "data_link_check": data_link,
        "range_accuracy": range_accuracy,
        "near_blind_zone": near_blind_zone,
        "angle_accuracy": angle_accuracy,
        "light_robustness": light_robustness,
        "material_response": material_response,
        "incidence_angle": incidence_angle,
        "motion_distortion_deskew": motion_deskew,
        "latest_data_link_report": latest_data_link_report,
        "latest_range_report": latest_range_report,
        "latest_near_report": latest_near_report,
        "latest_angle_report": latest_angle_report,
        "latest_light_report": latest_light_report,
        "latest_material_report": latest_material_report,
        "latest_incidence_report": latest_incidence_report,
        "latest_deskew_report": latest_deskew_report,
        "latest_reports": list_reports(limit=6),
        "latest_range_reports": list_range_reports(limit=6),
        "latest_near_reports": list_near_reports(limit=6),
        "latest_angle_reports": list_angle_reports(limit=6),
        "latest_light_reports": list_light_reports(limit=6),
        "latest_material_reports": list_material_reports(limit=6),
        "latest_incidence_reports": list_incidence_reports(limit=6),
        "latest_deskew_reports": list_deskew_light_runs(limit=6),
    }


def topic_list():
    return run_shell("ros2 topic list -t", timeout=5)


def node_list():
    return run_shell("ros2 node list", timeout=5)


def parse_laserscan_yaml(text):
    payload = {
        "frame_id": None,
        "angle_min": None,
        "angle_max": None,
        "angle_increment": None,
        "range_min": None,
        "range_max": None,
        "ranges": [],
    }

    in_ranges = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line == "---":
            continue

        if line.startswith("frame_id:"):
            payload["frame_id"] = line.split(":", 1)[1].strip().strip("'\"")
            in_ranges = False
            continue

        for key in ("angle_min", "angle_max", "angle_increment", "range_min", "range_max"):
            if line.startswith(f"{key}:"):
                try:
                    payload[key] = parse_float(line.split(":", 1)[1])
                except ValueError:
                    payload[key] = None
                in_ranges = False
                break
        else:
            if line.startswith("ranges:"):
                in_ranges = True
                rest = line.split(":", 1)[1].strip()
                if rest.startswith("[") and rest.endswith("]"):
                    values = rest[1:-1].split(",")
                    payload["ranges"].extend([
                        parse_float(value) for value in values if value.strip()
                    ])
                continue

            if line.startswith("intensities:"):
                in_ranges = False
                continue

            if in_ranges and line.startswith("- "):
                try:
                    payload["ranges"].append(parse_float(line[2:]))
                except ValueError:
                    payload["ranges"].append(math.nan)

    finite_values = [value for value in payload["ranges"] if math.isfinite(value)]
    payload["point_count"] = len(payload["ranges"])
    payload["finite_count"] = len(finite_values)
    payload["finite_min"] = min(finite_values) if finite_values else None
    payload["finite_max"] = max(finite_values) if finite_values else None
    payload["ranges"] = [
        value if math.isfinite(value) else None
        for value in payload["ranges"]
    ]
    return payload


def scan_stream_alive():
    process = SCAN_STREAM.get("process")
    return process is not None and process.poll() is None


def stop_scan_stream():
    with SCAN_STREAM_LOCK:
        process = SCAN_STREAM.get("process")
        SCAN_STREAM["process"] = None
        SCAN_STREAM["thread"] = None

    if process is not None and process.poll() is None:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def stop_scan_stream_response():
    stop_scan_stream()
    return {"ok": True, "stopped": True}


def stop_all_workbench_processes():
    results = {"scan_stream": stop_scan_stream_response()}
    for name in MANAGED_PROCESS_NAMES:
        results[name] = stop_process(name)
    return results


def shutdown_server_later(server, delay_s=0.2):
    def run_shutdown():
        time.sleep(delay_s)
        server.shutdown()

    thread = threading.Thread(target=run_shutdown, daemon=True)
    thread.start()


def store_scan_sample(topic, text):
    if "ranges:" not in text:
        return

    try:
        sample = parse_laserscan_yaml(text)
    except Exception:
        return

    sample["topic"] = topic
    received_at = time.time()
    sample["received_at"] = received_at
    with SCAN_STREAM_LOCK:
        if SCAN_STREAM.get("topic") == topic:
            SCAN_STREAM["sample"] = sample
            SCAN_STREAM["updated_at"] = received_at
            SCAN_STREAM["last_error"] = None


def scan_stream_reader(process, topic):
    buffer = []
    error_tail = []
    try:
        for raw_line in process.stdout:
            line = raw_line.strip()
            if line == "---":
                if buffer:
                    store_scan_sample(topic, "".join(buffer))
                    buffer = []
                continue

            buffer.append(raw_line)
            if len(buffer) > 12000:
                buffer = buffer[-12000:]
            if "ranges:" not in raw_line and len(error_tail) < 20:
                error_tail.append(raw_line.strip())

        if buffer:
            store_scan_sample(topic, "".join(buffer))
    finally:
        with SCAN_STREAM_LOCK:
            if SCAN_STREAM.get("process") is process:
                detail = "\n".join(line for line in error_tail[-8:] if line)
                SCAN_STREAM["last_error"] = detail or "雷达数据监听已结束"
                SCAN_STREAM["process"] = None
                SCAN_STREAM["thread"] = None


def ensure_scan_stream(topic):
    with SCAN_STREAM_LOCK:
        if SCAN_STREAM.get("topic") == topic and scan_stream_alive():
            return

    stop_scan_stream()
    command = f"PYTHONUNBUFFERED=1 ros2 topic echo --full-length {shlex.quote(topic)}"
    process = subprocess.Popen(
        ["bash", "-lc", bash_command(command)],
        cwd=str(WORKSPACE_ROOT),
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=1,
        preexec_fn=os.setsid,
    )
    thread = threading.Thread(target=scan_stream_reader, args=(process, topic), daemon=True)
    with SCAN_STREAM_LOCK:
        SCAN_STREAM.update({
            "topic": topic,
            "process": process,
            "thread": thread,
            "sample": None,
            "updated_at": None,
            "last_error": None,
        })
    thread.start()


def scan_snapshot(params):
    topic = normalize_scan_topic(params.get("topic"))
    timeout_s = min(max(float(params.get("timeout") or 0.2), 0.0), 2.0)
    ensure_scan_stream(topic)

    deadline = time.time() + timeout_s
    while True:
        with SCAN_STREAM_LOCK:
            sample = SCAN_STREAM.get("sample") if SCAN_STREAM.get("topic") == topic else None
            updated_at = SCAN_STREAM.get("updated_at")
            last_error = SCAN_STREAM.get("last_error")

        if sample is not None:
            payload = dict(sample)
            payload["age_s"] = max(0.0, time.time() - updated_at) if updated_at else None
            return {"ok": True, "sample": payload}

        if time.time() >= deadline:
            return {
                "ok": False,
                "topic": topic,
                "message": "未收到雷达数据",
                "detail": last_error or f"请确认顶部“雷达扫描话题”填写为 {topic}，并且外部程序正在发布雷达扫描数据。",
            }

        time.sleep(0.02)


class WorkbenchHandler(BaseHTTPRequestHandler):
    server_version = "LidarEvalWorkbench/0.2"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def send_json(self, payload, status=HTTPStatus.OK):
        raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def serve_file(self, path):
        if not path.exists() or not path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return

        content_type = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
        }.get(path.suffix.lower(), "application/octet-stream")

        raw = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)

        try:
            if path in ("/", "/index.html"):
                self.serve_file(STATIC_ROOT / "index.html")
            elif path.startswith("/static/"):
                relative = Path(path[len("/static/"):])
                if ".." in relative.parts:
                    self.send_error(HTTPStatus.BAD_REQUEST)
                    return
                self.serve_file(STATIC_ROOT / relative)
            elif path == "/api/status":
                self.send_json(status_payload())
            elif path == "/api/topics":
                self.send_json(topic_list())
            elif path == "/api/nodes":
                self.send_json(node_list())
            elif path == "/api/scan-snapshot":
                query = {}
                if parsed.query:
                    for item in parsed.query.split("&"):
                        if "=" in item:
                            key, value = item.split("=", 1)
                            query[unquote(key)] = unquote(value)
                self.send_json(scan_snapshot(query))
            elif path == "/api/deskew-replay/runs":
                self.send_json({"runs": list_deskew_replay_runs(limit=20)})
            elif path == "/api/deskew-replay/frame":
                query = {
                    key: values[-1]
                    for key, values in parse_qs(parsed.query).items()
                    if values
                }
                self.send_json(read_deskew_replay_frame(query))
            elif path == "/api/deskew-replay/metrics":
                query = {
                    key: values[-1]
                    for key, values in parse_qs(parsed.query).items()
                    if values
                }
                self.send_json(read_deskew_replay_metrics(query))
            elif path == "/api/logs":
                data = {
                    "data_link_check": tail_log(process_info("data_link_check")["log_path"]),
                    "range_accuracy": tail_log(process_info("range_accuracy")["log_path"]),
                    "near_blind_zone": tail_log(process_info("near_blind_zone")["log_path"]),
                    "angle_accuracy": tail_log(process_info("angle_accuracy")["log_path"]),
                    "light_robustness": tail_log(process_info("light_robustness")["log_path"]),
                    "material_response": tail_log(process_info("material_response")["log_path"]),
                    "incidence_angle": tail_log(process_info("incidence_angle")["log_path"]),
                    "motion_distortion_deskew": tail_log(process_info("motion_distortion_deskew")["log_path"]),
                }
                self.send_json(data)
            elif path == "/api/reports":
                self.send_json({"reports": list_reports()})
            elif path.startswith("/api/reports/"):
                run_id = path.split("/", 3)[-1]
                self.send_json(read_report(run_id))
            elif path == "/api/range-reports":
                self.send_json({"reports": list_range_reports()})
            elif path.startswith("/api/range-reports/"):
                run_id = path.split("/", 3)[-1]
                self.send_json(read_range_report(run_id))
            elif path == "/api/near-blind-zone-reports":
                self.send_json({"reports": list_near_reports()})
            elif path.startswith("/api/near-blind-zone-reports/"):
                run_id = path.split("/", 3)[-1]
                self.send_json(read_near_report(run_id))
            elif path == "/api/angle-accuracy-reports":
                self.send_json({"reports": list_angle_reports()})
            elif path.startswith("/api/angle-accuracy-reports/"):
                run_id = path.split("/", 3)[-1]
                self.send_json(read_angle_report(run_id))
            elif path == "/api/light-robustness-reports":
                self.send_json({"reports": list_light_reports()})
            elif path.startswith("/api/light-robustness-reports/"):
                run_id = path.split("/", 3)[-1]
                self.send_json(read_light_report(run_id))
            elif path == "/api/material-response-reports":
                self.send_json({"reports": list_material_reports()})
            elif path.startswith("/api/material-response-reports/"):
                run_id = path.split("/", 3)[-1]
                self.send_json(read_material_report(run_id))
            elif path == "/api/incidence-angle-reports":
                self.send_json({"reports": list_incidence_reports()})
            elif path.startswith("/api/incidence-angle-reports/"):
                run_id = path.split("/", 3)[-1]
                self.send_json(read_incidence_report(run_id))
            else:
                self.send_error(HTTPStatus.NOT_FOUND)
        except FileNotFoundError:
            self.send_error(HTTPStatus.NOT_FOUND)
        except subprocess.TimeoutExpired as exc:
            self.send_json({"error": "command timeout", "detail": str(exc)}, HTTPStatus.GATEWAY_TIMEOUT)
        except Exception as exc:
            self.send_json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path

        try:
            params = read_json_body(self)
            if path == "/api/scan-stream/stop":
                self.send_json(stop_scan_stream_response())
            elif path == "/api/workbench/shutdown":
                stopped = stop_all_workbench_processes()
                self.send_json({
                    "ok": True,
                    "message": "工作台正在关闭，已请求停止后台进程。",
                    "stopped": stopped,
                })
                shutdown_server_later(self.server)
            elif path == "/api/data-link/start":
                self.send_json(start_data_link_check(params))
            elif path == "/api/data-link/stop":
                self.send_json(stop_process("data_link_check"))
            elif path == "/api/range-accuracy/start":
                self.send_json(start_range_accuracy(params))
            elif path == "/api/range-accuracy/continue":
                self.send_json(send_process_input("range_accuracy", "\n"))
            elif path == "/api/range-accuracy/quit":
                self.send_json(send_process_input("range_accuracy", "q\n"))
            elif path == "/api/range-accuracy/stop":
                self.send_json(stop_process("range_accuracy"))
            elif path == "/api/near-blind-zone/start":
                self.send_json(start_near_blind_zone(params))
            elif path == "/api/near-blind-zone/continue":
                self.send_json(send_process_input("near_blind_zone", "\n"))
            elif path == "/api/near-blind-zone/quit":
                self.send_json(send_process_input("near_blind_zone", "q\n"))
            elif path == "/api/near-blind-zone/stop":
                self.send_json(stop_process("near_blind_zone"))
            elif path == "/api/angle-accuracy/start":
                self.send_json(start_angle_accuracy(params))
            elif path == "/api/angle-accuracy/continue":
                self.send_json(send_process_input("angle_accuracy", "\n"))
            elif path == "/api/angle-accuracy/quit":
                self.send_json(send_process_input("angle_accuracy", "q\n"))
            elif path == "/api/angle-accuracy/stop":
                self.send_json(stop_process("angle_accuracy"))
            elif path == "/api/light-robustness/start":
                self.send_json(start_light_robustness(params))
            elif path == "/api/light-robustness/continue":
                self.send_json(send_process_input("light_robustness", "\n"))
            elif path == "/api/light-robustness/quit":
                self.send_json(send_process_input("light_robustness", "q\n"))
            elif path == "/api/light-robustness/stop":
                self.send_json(stop_process("light_robustness"))
            elif path == "/api/material-response/start":
                self.send_json(start_material_response(params))
            elif path == "/api/material-response/continue":
                self.send_json(send_process_input("material_response", "\n"))
            elif path == "/api/material-response/quit":
                self.send_json(send_process_input("material_response", "q\n"))
            elif path == "/api/material-response/stop":
                self.send_json(stop_process("material_response"))
            elif path == "/api/incidence-angle/start":
                self.send_json(start_incidence_angle(params))
            elif path == "/api/incidence-angle/continue":
                self.send_json(send_process_input("incidence_angle", "\n"))
            elif path == "/api/incidence-angle/quit":
                self.send_json(send_process_input("incidence_angle", "q\n"))
            elif path == "/api/incidence-angle/stop":
                self.send_json(stop_process("incidence_angle"))
            elif path == "/api/motion-deskew/start":
                self.send_json(start_motion_distortion_deskew(params))
            elif path == "/api/motion-deskew/static-ready":
                self.send_json(send_process_input("motion_distortion_deskew", "\n"))
            elif path == "/api/motion-deskew/motion-ready":
                self.send_json(send_process_input("motion_distortion_deskew", "\n"))
            elif path == "/api/motion-deskew/stop":
                self.send_json(stop_process("motion_distortion_deskew"))
            else:
                self.send_error(HTTPStatus.NOT_FOUND)
        except subprocess.TimeoutExpired as exc:
            self.send_json({"error": "command timeout", "detail": str(exc)}, HTTPStatus.GATEWAY_TIMEOUT)
        except Exception as exc:
            self.send_json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    LOG_ROOT.mkdir(parents=True, exist_ok=True)
    try:
        server = WorkbenchServer((args.host, args.port), WorkbenchHandler)
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            print(f"端口 {args.port} 已被占用，工作台可能已经在运行。")
            print(f"请直接打开 http://{args.host}:{args.port}")
            print(f"如需另开一个实例，可运行: python3 lidar_eval_workbench/app.py --port {args.port + 1}")
            return 2
        raise

    print(f"LiDAR Eval Workbench: http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_all_workbench_processes()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
