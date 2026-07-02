#!/usr/bin/env python3

import argparse     # 解析命令行参数，例如 --materials、--scan-topic 等。
import csv          # 写 CSV 结果文件，便于表格软件和后续脚本复查。
import math         # 提供角度换算、三角函数、平方根和有限数判断。
import statistics   # 提供 mean、median、stdev 等基础统计函数。
import sys          # 用于在脚本入口处返回 main() 的退出码。
import time         # 在人工调整材料后等待目标稳定。
from datetime import datetime       # 生成带时间戳的结果目录名。
from pathlib import Path            # 跨平台拼接和创建结果目录。

import rclpy
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data       # 传感器数据常用 QoS。
from sensor_msgs.msg import LaserScan               # ROS 2 标准 2D 雷达消息。


STATUS_NO_DATA = "NO_DATA"
STATUS_DATA_INSUFFICIENT = "DATA_INSUFFICIENT"
STATUS_METRICS_ONLY = "METRICS_ONLY"
STATUS_METRICS_ONLY_WITH_WARNINGS = "METRICS_ONLY_WITH_WARNINGS"

# 单帧距离估计口径与 range_accuracy_check.py 保持一致。
# 先取距离较小的一批目标点，再取这批近距离点的中位数。
NEAR_DISTANCE_RATIO = 0.10
NEAR_DISTANCE_MIN_COUNT = 3


def stamp_to_sec(stamp):
    """把 ROS 2 消息时间戳转换成秒。

    LaserScan.header.stamp 由 sec 和 nanosec 两部分组成。写入逐帧 CSV 时，
    转成一个浮点秒数更方便观察相邻帧间隔和后续画图分析。
    """

    return stamp.sec + stamp.nanosec * 1e-9


def format_optional(value, digits=6):
    """把可能为空的统计值格式化成适合写入 CSV/Markdown 的字符串。"""

    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def markdown_cell(value):
    """把任意值整理成适合放进 Markdown 表格单元格的文本。"""

    text = format_optional(value)
    return (
        text.replace("\\", "\\\\")
        .replace("|", "\\|")
        .replace("\n", " ")
        .replace("\r", " ")
    )


def ensure_finite(name, value):
    """检查浮点参数必须是有限数值。"""

    if not math.isfinite(value):
        raise ValueError(f"{name} 必须是有限数值，不能是 nan 或 inf。")


def percentile(values, percent):
    """计算线性插值百分位数，用于统计 P95/P99 绝对误差。"""

    if not values:
        return None

    sorted_values = sorted(values)
    if len(sorted_values) == 1:
        return sorted_values[0]

    rank = (percent / 100.0) * (len(sorted_values) - 1)
    low_index = int(math.floor(rank))
    high_index = int(math.ceil(rank))

    if low_index == high_index:
        return sorted_values[low_index]

    weight = rank - low_index
    return (
        sorted_values[low_index] * (1.0 - weight)
        + sorted_values[high_index] * weight
    )


def circular_angle_diff(angle_rad, center_rad):
    """计算两个角度的最短差值，并规范到 [-pi, pi]。"""

    return math.atan2(
        math.sin(angle_rad - center_rad),
        math.cos(angle_rad - center_rad),
    )


def safe_label(label):
    """把测试标签整理成适合放入目录名的字符串。"""

    cleaned = []
    for char in label:
        if char.isalnum() or char in ("-", "_"):
            cleaned.append(char)
        else:
            cleaned.append("_")
    return "".join(cleaned).strip("_")


def mean_optional(values):
    """计算均值；列表为空时返回 None。"""

    return statistics.mean(values) if values else None


def median_optional(values):
    """计算中位数；列表为空时返回 None。"""

    return statistics.median(values) if values else None


def estimate_frame_distance(target_values):
    """用近距离点集的中位数估计单帧目标距离。"""

    if not target_values:
        return None

    sorted_values = sorted(target_values)
    near_count = max(
        NEAR_DISTANCE_MIN_COUNT,
        math.ceil(len(sorted_values) * NEAR_DISTANCE_RATIO),
    )
    near_count = min(len(sorted_values), near_count)
    near_values = sorted_values[:near_count]
    return statistics.median(near_values)


class MaterialResponseSampler(Node):
    """材质响应测试采样节点。

    节点只负责订阅 LaserScan 并在采样窗口内缓存消息。测试人员调整材料
    时，collecting 为 False，收到的消息不会被保存；开始某个材料条件
    采集后，collecting 设置为 True，回调才会把 LaserScan 放入缓存。
    """

    def __init__(self, scan_topic):
        """创建 LaserScan 订阅器。"""

        super().__init__("material_response_checker")
        self.scan_messages = []
        self.collecting = False

        self.create_subscription(
            LaserScan,
            scan_topic,
            self.on_scan,
            qos_profile_sensor_data,
        )

    def reset(self):
        """清空当前材料条件的消息缓存。"""

        self.scan_messages = []

    def on_scan(self, msg):
        """LaserScan 订阅回调。"""

        if self.collecting:
            self.scan_messages.append(msg)


def collect_messages(node, frames, timeout):
    """收集单个材料条件的 LaserScan 消息。"""

    node.reset()
    node.collecting = True
    deadline = time.monotonic() + timeout

    while (
        rclpy.ok()
        and len(node.scan_messages) < frames
        and time.monotonic() < deadline
    ):
        rclpy.spin_once(node, timeout_sec=0.1)

    node.collecting = False
    return list(node.scan_messages)


def range_limits(msg):
    """从 LaserScan 中取得可用量程上下限。"""

    return msg.range_min, msg.range_max


def validate_scan_metadata(msg):
    """检查单帧 LaserScan 的角度和量程元数据是否可用于统计。"""

    if not math.isfinite(msg.angle_min):
        return "angle_min 非有限数值"
    if not math.isfinite(msg.angle_max):
        return "angle_max 非有限数值"
    if not math.isfinite(msg.angle_increment):
        return "angle_increment 非有限数值"
    if msg.angle_increment == 0.0:
        return "angle_increment 不能为 0"
    if not math.isfinite(msg.range_min):
        return "range_min 非有限数值"
    if not math.isfinite(msg.range_max):
        return "range_max 非有限数值"
    if msg.range_min < 0.0:
        return "range_min 不能小于 0"
    if msg.range_max <= msg.range_min:
        return "range_max 必须大于 range_min"
    return None


def extract_target_values(msg, center_angle_deg, target_distance_m, args):
    """从单帧 LaserScan 中提取目标板相关距离点。"""

    center_rad = math.radians(center_angle_deg)
    half_window_rad = math.radians(args.angle_window_deg / 2.0)
    min_range, max_range = range_limits(msg)

    roi_values = []
    target_values = []

    for index, distance in enumerate(msg.ranges):
        if not math.isfinite(distance):
            continue
        if distance < min_range or distance > max_range:
            continue

        angle_rad = msg.angle_min + msg.angle_increment * index
        if abs(circular_angle_diff(angle_rad, center_rad)) > half_window_rad:
            continue

        roi_values.append(distance)

        if abs(distance - target_distance_m) <= args.distance_gate_m:
            target_values.append(distance)

    return roi_values, target_values


def is_error_outlier(abs_error, args):
    """判断一个有效帧是否属于误差异常帧。"""

    if args.outlier_error_m <= 0.0:
        return False
    return abs_error > args.outlier_error_m


def status_from_counts(
    received_frames,
    valid_frames,
    no_target_frames,
    error_outlier_frames,
    invalid_scan_metadata_frames,
    args,
):
    """根据采样量和有效帧数给单组测试生成机器可读状态。"""

    if received_frames == 0:
        return "no_scan_data"
    if valid_frames == 0:
        return "no_valid_frames"

    has_warning = (
        no_target_frames > 0
        or error_outlier_frames > 0
        or invalid_scan_metadata_frames > 0
    )
    if received_frames < args.frames:
        return "timeout_with_warnings" if has_warning else "timeout_with_valid_frames"

    if invalid_scan_metadata_frames > 0:
        return "valid_with_invalid_scan_metadata"
    if no_target_frames > 0 and error_outlier_frames > 0:
        return "valid_with_warnings"
    if no_target_frames > 0:
        return "valid_with_no_target_frames"
    if error_outlier_frames > 0:
        return "valid_with_outliers"
    return "valid"


def build_notes(
    received_frames,
    valid_frames,
    no_target_frames,
    no_roi_frames,
    gate_rejected_frames,
    error_outlier_frames,
    invalid_scan_metadata_frames,
    args,
):
    """生成单个材料条件的中文备注信息。"""

    notes = []

    if received_frames == 0:
        notes.append("未收到扫描数据")
        return "；".join(notes)

    if received_frames < args.frames:
        notes.append("未在超时时间内采满计划帧数")

    if invalid_scan_metadata_frames > 0:
        notes.append(
            f"{invalid_scan_metadata_frames} 帧扫描角度或量程元数据无效"
        )

    if valid_frames == 0:
        valid_metadata_frames = received_frames - invalid_scan_metadata_frames
        if invalid_scan_metadata_frames == received_frames:
            notes.append("全部扫描帧元数据无效，无法判断目标点")
        elif no_roi_frames == valid_metadata_frames:
            notes.append("角度窗口内没有有效点，检查扫描话题、目标方向或角度窗口")
        elif gate_rejected_frames > 0:
            notes.append("角度窗口内有点但距离筛选后为空，检查目标距离或距离筛选窗口")
        else:
            notes.append("目标角度窗口和距离筛选窗口内没有有效点")
    elif no_target_frames > 0:
        notes.append("存在无目标帧")
        if gate_rejected_frames > 0:
            notes.append("部分帧被距离筛选窗口排除")

    if error_outlier_frames > 0:
        notes.append("存在误差异常帧")

    return "；".join(notes)


def analyze_condition(messages, condition, args, test_index):
    """分析单个材料条件下的距离响应。"""

    target_distance_m = condition.get(
        "actual_target_distance_m",
        condition.get("target_distance_m", args.target_distance_m),
    )
    center_angle_deg = condition.get("center_angle_deg", args.center_angle_deg)

    frame_rows = []
    measurements = []
    errors = []
    abs_errors = []
    roi_counts = []
    target_counts = []
    roi_min_values = []
    roi_median_values = []
    nearest_roi_values = []
    no_target_frames = 0
    no_roi_frames = 0
    gate_rejected_frames = 0
    error_outlier_frames = 0
    invalid_scan_metadata_frames = 0

    for frame_index, msg in enumerate(messages):
        measured_distance = None
        error = None
        abs_error = None
        roi_min_distance = None
        roi_median_distance = None
        nearest_roi_distance = None
        is_error_outlier_frame = False
        is_abnormal_frame = False
        scan_metadata_error = validate_scan_metadata(msg)
        status = "no_target_points"

        if scan_metadata_error is not None:
            roi_count = 0
            target_count = 0
            target_values = []
            invalid_scan_metadata_frames += 1
            is_abnormal_frame = True
            status = "invalid_scan_metadata"
        else:
            roi_values, target_values = extract_target_values(
                msg,
                center_angle_deg,
                target_distance_m,
                args,
            )
            roi_count = len(roi_values)
            target_count = len(target_values)
            roi_min_distance = min(roi_values) if roi_values else None
            roi_median_distance = median_optional(roi_values)
            nearest_roi_distance = (
                min(roi_values, key=lambda value: abs(value - target_distance_m))
                if roi_values
                else None
            )

        roi_counts.append(roi_count)
        target_counts.append(target_count)
        if roi_min_distance is not None:
            roi_min_values.append(roi_min_distance)
        if roi_median_distance is not None:
            roi_median_values.append(roi_median_distance)
        if nearest_roi_distance is not None:
            nearest_roi_values.append(nearest_roi_distance)

        if scan_metadata_error is None and target_values:
            measured_distance = estimate_frame_distance(target_values)
            error = measured_distance - target_distance_m
            abs_error = abs(error)
            is_error_outlier_frame = is_error_outlier(abs_error, args)
            is_abnormal_frame = is_error_outlier_frame

            measurements.append(measured_distance)
            errors.append(error)
            abs_errors.append(abs_error)
            status = "error_outlier" if is_error_outlier_frame else "valid"
        elif scan_metadata_error is None:
            no_target_frames += 1
            is_abnormal_frame = True
            if roi_count == 0:
                no_roi_frames += 1
                status = "no_roi_points"
            else:
                gate_rejected_frames += 1
                status = "gate_rejected"

        if is_error_outlier_frame:
            error_outlier_frames += 1

        frame_row = {
            "test_index": test_index,
            "frame_index": frame_index,
            "stamp_s": stamp_to_sec(msg.header.stamp),
            "roi_valid_count": roi_count,
            "target_valid_count": target_count,
            "roi_min_distance_m": roi_min_distance,
            "roi_median_distance_m": roi_median_distance,
            "nearest_roi_distance_m": nearest_roi_distance,
            "measured_distance_m": measured_distance,
            "error_m": error,
            "abs_error_m": abs_error,
            "is_error_outlier": is_error_outlier_frame,
            "is_abnormal": is_abnormal_frame,
            "scan_metadata_error": scan_metadata_error,
            "status": status,
        }
        frame_row.update(condition)
        frame_rows.append(frame_row)

    valid_frames = len(measurements)
    received_frames = len(messages)
    valid_frame_rate = valid_frames / received_frames if received_frames else 0.0
    no_target_frame_rate = (
        no_target_frames / received_frames
        if received_frames
        else 0.0
    )
    error_outlier_frame_rate = (
        error_outlier_frames / received_frames
        if received_frames
        else 0.0
    )
    abnormal_frames = (
        no_target_frames
        + error_outlier_frames
        + invalid_scan_metadata_frames
    )
    abnormal_frame_rate = (
        abnormal_frames / received_frames
        if received_frames
        else 0.0
    )
    rmse = (
        math.sqrt(statistics.mean([value * value for value in errors]))
        if errors
        else None
    )

    summary = {
        "test_index": test_index,
        "status": status_from_counts(
            received_frames,
            valid_frames,
            no_target_frames,
            error_outlier_frames,
            invalid_scan_metadata_frames,
            args,
        ),
        "target_distance_m": target_distance_m,
        "center_angle_deg": center_angle_deg,
        "requested_frames": args.frames,
        "received_frames": received_frames,
        "valid_frames": valid_frames,
        "no_target_frames": no_target_frames,
        "no_roi_frames": no_roi_frames,
        "gate_rejected_frames": gate_rejected_frames,
        "error_outlier_frames": error_outlier_frames,
        "invalid_scan_metadata_frames": invalid_scan_metadata_frames,
        "abnormal_frames": abnormal_frames,
        "valid_frame_rate": valid_frame_rate,
        "no_target_frame_rate": no_target_frame_rate,
        "error_outlier_frame_rate": error_outlier_frame_rate,
        "abnormal_frame_rate": abnormal_frame_rate,
        "mean_distance_m": mean_optional(measurements),
        "mean_error_m": mean_optional(errors),
        "std_error_m": (
            statistics.stdev(errors)
            if len(errors) >= 2
            else None
        ),
        "rmse_m": rmse,
        "p95_abs_error_m": percentile(abs_errors, 95),
        "p99_abs_error_m": percentile(abs_errors, 99),
        "min_error_m": min(errors) if errors else None,
        "max_error_m": max(errors) if errors else None,
        "mean_roi_valid_count": mean_optional(roi_counts),
        "mean_target_valid_count": mean_optional(target_counts),
        "roi_present_frames": sum(1 for count in roi_counts if count > 0),
        "target_present_frames": sum(1 for count in target_counts if count > 0),
        "mean_roi_min_distance_m": mean_optional(roi_min_values),
        "mean_roi_median_distance_m": mean_optional(roi_median_values),
        "mean_nearest_roi_distance_m": mean_optional(nearest_roi_values),
        "notes": build_notes(
            received_frames,
            valid_frames,
            no_target_frames,
            no_roi_frames,
            gate_rejected_frames,
            error_outlier_frames,
            invalid_scan_metadata_frames,
            args,
        ),
    }
    summary.update(condition)

    return summary, frame_rows


def summarize_run_status(summaries, test_name):
    """生成 Markdown 报告开头使用的测试状态说明。"""

    if not summaries:
        return STATUS_NO_DATA, f"未采集任何{test_name}条件，无法形成指标。"

    if all(summary["received_frames"] == 0 for summary in summaries):
        return (
            STATUS_DATA_INSUFFICIENT,
            "所有测试条件均未收到扫描数据，请检查扫描话题和雷达数据发布状态。",
        )

    if all(summary["valid_frames"] == 0 for summary in summaries):
        return (
            STATUS_DATA_INSUFFICIENT,
            "所有测试条件均未提取到目标点，请检查目标方向、目标距离和筛选窗口。",
        )

    if any(summary["valid_frames"] == 0 for summary in summaries):
        return (
            STATUS_METRICS_ONLY_WITH_WARNINGS,
            "已生成统计指标，但部分测试条件没有有效目标帧；本脚本不内置 PASS/FAIL 判定。",
        )

    if any(summary["abnormal_frames"] > 0 for summary in summaries):
        return (
            STATUS_METRICS_ONLY_WITH_WARNINGS,
            "已生成统计指标，但存在无目标帧、误差异常帧或扫描元数据异常帧；本脚本不内置 PASS/FAIL 判定。",
        )

    return (
        STATUS_METRICS_ONLY,
        "已生成统计指标；本脚本不内置 PASS/FAIL 判定，应结合产品阈值进行解释。",
    )


def write_csv(path, rows, fields):
    """按给定字段顺序写出 CSV。"""

    with path.open("w", newline="", encoding="utf-8") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=fields)
        writer.writeheader()
        for item in rows:
            row = {}
            for field in fields:
                row[field] = format_optional(item.get(field))
            writer.writerow(row)


# 默认材料序列只作为常见测试模板。真实交付时，建议通过 --materials
# 输入实验室实际使用的材料名称，并用 --material-sample-ids 记录样件编号。
DEFAULT_MATERIALS = [
    "white_matte_board",
    "black_matte_board",
    "black_rubber",
    "clear_glass",
    "brushed_metal",
    "reflective_tape",
]

DEFAULT_MATERIAL_GROUPS = [
    "baseline",
    "low_reflectance",
    "low_reflectance",
    "transparent",
    "specular",
    "retroreflective",
]


SUMMARY_FIELDS = [
    "test_index",
    "material_label",
    "material_group",
    "material_description",
    "material_sample_id",
    "surface_condition",
    "background_distance_m",
    "planned_incidence_angle_deg",
    "actual_incidence_angle_deg",
    "configured_target_distance_m",
    "actual_target_distance_m",
    "actual_geometry_source",
    "target_distance_m",
    "center_angle_deg",
    "target_width_m",
    "target_height_m",
    "status",
    "requested_frames",
    "received_frames",
    "valid_frames",
    "no_target_frames",
    "no_roi_frames",
    "gate_rejected_frames",
    "error_outlier_frames",
    "invalid_scan_metadata_frames",
    "abnormal_frames",
    "valid_frame_rate",
    "no_target_frame_rate",
    "error_outlier_frame_rate",
    "abnormal_frame_rate",
    "mean_distance_m",
    "mean_error_m",
    "std_error_m",
    "rmse_m",
    "p95_abs_error_m",
    "p99_abs_error_m",
    "min_error_m",
    "max_error_m",
    "mean_roi_valid_count",
    "mean_target_valid_count",
    "roi_present_frames",
    "target_present_frames",
    "mean_roi_min_distance_m",
    "mean_roi_median_distance_m",
    "mean_nearest_roi_distance_m",
    "notes",
    "run_time",
    "scan_topic",
    "angle_window_deg",
    "distance_gate_m",
    "distance_gate_enabled",
    "outlier_error_m",
    "timeout_s",
]

FRAME_FIELDS = [
    "test_index",
    "material_label",
    "material_group",
    "material_description",
    "material_sample_id",
    "surface_condition",
    "background_distance_m",
    "planned_incidence_angle_deg",
    "actual_incidence_angle_deg",
    "configured_target_distance_m",
    "actual_target_distance_m",
    "actual_geometry_source",
    "center_angle_deg",
    "target_width_m",
    "target_height_m",
    "frame_index",
    "stamp_s",
    "roi_valid_count",
    "target_valid_count",
    "roi_min_distance_m",
    "roi_median_distance_m",
    "nearest_roi_distance_m",
    "measured_distance_m",
    "error_m",
    "abs_error_m",
    "is_error_outlier",
    "is_abnormal",
    "scan_metadata_error",
    "status",
]


def parse_args():
    """解析材质响应测试的命令行参数。

    本脚本只从 LaserScan 话题层面采集数据，不读取 Gazebo 材质属性，
    也不要求真实传感器或仿真传感器使用不同流程。材料名称、材料分组
    和样件编号均由测试人员通过命令行记录。
    """

    parser = argparse.ArgumentParser(
        description="固定距离固定方向目标板材质响应测试",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例:\n"
            "  ros2 run lidar_data_link_demo material_response_checker "
            "--scan-topic /scan --materials white_board black_board metal\n"
            "  ros2 run lidar_data_link_demo material_response_checker "
            "--target-distance-m 1.0 --frames 100 --auto-confirm\n"
        ),
    )
    parser.add_argument(
        "--scan-topic",
        default="/scan",
        help="LaserScan 话题名，默认 /scan",
    )
    parser.add_argument(
        "--materials",
        nargs="+",
        default=DEFAULT_MATERIALS,
        metavar="LABEL",
        help="材料标签序列，默认给出 6 类常见材料模板",
    )
    parser.add_argument(
        "--material-groups",
        nargs="+",
        default=None,
        metavar="GROUP",
        help="材料类别序列；数量必须与 --materials 一致",
    )
    parser.add_argument(
        "--material-descriptions",
        nargs="+",
        default=None,
        metavar="DESC",
        help="材料说明序列；数量必须与 --materials 一致，带空格时请加引号",
    )
    parser.add_argument(
        "--material-sample-ids",
        nargs="+",
        default=None,
        metavar="ID",
        help="材料样件编号序列；数量必须与 --materials 一致",
    )
    parser.add_argument(
        "--surface-conditions",
        nargs="+",
        default=None,
        metavar="COND",
        help="表面状态序列，例如 clean dusty scratched；数量必须与材料一致",
    )
    parser.add_argument(
        "--background-distance-m",
        type=float,
        default=None,
        help="目标后方背景距离，单位 m；透明材料测试时建议记录",
    )
    parser.add_argument(
        "--target-distance-m",
        type=float,
        default=1.0,
        help="雷达中心到目标表面的真实距离，单位 m，默认 1.0",
    )
    parser.add_argument(
        "--center-angle-deg",
        type=float,
        default=0.0,
        help="目标板中心方向，单位 deg，默认 0 表示正前方",
    )
    parser.add_argument(
        "--incidence-angle-deg",
        type=float,
        default=0.0,
        help="材料测试中保持的入射角，单位 deg，默认 0 表示正入射",
    )
    parser.add_argument(
        "--actual-incidence-angle-deg",
        type=float,
        default=None,
        help="现场实测入射角，单位 deg；未提供时使用 --incidence-angle-deg",
    )
    parser.add_argument(
        "--actual-target-distance-m",
        type=float,
        default=None,
        help="现场实测目标距离，单位 m；未提供时使用 --target-distance-m",
    )
    parser.add_argument(
        "--target-width-m",
        type=float,
        default=None,
        help="目标板宽度，单位 m；可选，用于报告记录",
    )
    parser.add_argument(
        "--target-height-m",
        type=float,
        default=None,
        help="目标板高度，单位 m；可选，用于报告记录",
    )
    parser.add_argument(
        "--angle-window-deg",
        type=float,
        default=6.0,
        help="角度 ROI 总宽度，默认 6 deg，即中心角左右各 3 deg",
    )
    parser.add_argument(
        "--distance-gate-m",
        type=float,
        default=0.30,
        help="目标距离筛选半宽，必须大于 0，默认目标距离 ±0.30 m",
    )
    parser.add_argument(
        "--outlier-error-m",
        type=float,
        default=0.10,
        help="异常帧绝对误差阈值，默认 0.10 m；设为 0 表示关闭该项",
    )
    parser.add_argument(
        "--frames",
        type=int,
        default=100,
        help="每种材料计划采集的 LaserScan 帧数，默认 100",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=25.0,
        help="每种材料最长采样等待时间，单位 s，默认 25",
    )
    parser.add_argument(
        "--settle-seconds",
        type=float,
        default=1.0,
        help="更换材料后等待稳定的时间，单位 s，默认 1",
    )
    parser.add_argument(
        "--output-dir",
        default="results/material_response",
        help="结果输出根目录，默认 results/material_response",
    )
    parser.add_argument(
        "--test-label",
        default="material_response",
        help="结果目录标签，默认 material_response",
    )
    parser.add_argument(
        "--auto-confirm",
        action="store_true",
        help="自动确认每种材料，适合非交互环境或脚本化测试",
    )

    args = parser.parse_args()
    try:
        validate_args(args)
    except ValueError as error:
        parser.error(str(error))
    return args


def expand_optional_list(values, count, default_value, field_name):
    """把可选的逐材料元数据扩展成与材料数量一致的列表。

    参数:
        values: 用户输入的列表，可能为 None。
        count: 材料数量。
        default_value: 用户未提供时使用的默认值。
        field_name: 参数名，用于错误提示。
    """

    if values is None:
        return [default_value for _ in range(count)]
    if len(values) != count:
        raise ValueError(f"{field_name} 数量必须与 --materials 一致。")
    return values


def validate_args(args):
    """检查和整理命令行参数。

    材质响应测试至少需要一种材料。各类逐材料元数据如果提供，数量必须
    与材料数量一致。帧数、超时、目标距离、角度窗口、距离筛选窗口和
    异常误差阈值也必须位于合理范围。
    """

    if not args.materials:
        raise ValueError("至少需要 1 种材料。")

    material_count = len(args.materials)

    if args.material_groups is None and args.materials == DEFAULT_MATERIALS:
        args.material_groups = list(DEFAULT_MATERIAL_GROUPS)
    else:
        args.material_groups = expand_optional_list(
            args.material_groups,
            material_count,
            "unspecified",
            "--material-groups",
        )

    args.material_descriptions = expand_optional_list(
        args.material_descriptions,
        material_count,
        "",
        "--material-descriptions",
    )
    args.material_sample_ids = expand_optional_list(
        args.material_sample_ids,
        material_count,
        "",
        "--material-sample-ids",
    )
    args.surface_conditions = expand_optional_list(
        args.surface_conditions,
        material_count,
        "",
        "--surface-conditions",
    )

    if args.frames <= 0:
        raise ValueError("--frames 必须大于 0。")

    ensure_finite("--timeout", args.timeout)
    if args.timeout <= 0.0:
        raise ValueError("--timeout 必须大于 0。")

    ensure_finite("--target-distance-m", args.target_distance_m)
    if args.target_distance_m <= 0.0:
        raise ValueError("--target-distance-m 必须大于 0。")

    ensure_finite("--center-angle-deg", args.center_angle_deg)

    actual_geometry_provided = (
        args.actual_incidence_angle_deg is not None
        or args.actual_target_distance_m is not None
    )

    validate_incidence_angle("--incidence-angle-deg", args.incidence_angle_deg)
    if args.actual_incidence_angle_deg is None:
        args.actual_incidence_angle_deg = args.incidence_angle_deg
    else:
        validate_incidence_angle(
            "--actual-incidence-angle-deg",
            args.actual_incidence_angle_deg,
        )

    if args.actual_target_distance_m is None:
        args.actual_target_distance_m = args.target_distance_m
    else:
        ensure_finite("--actual-target-distance-m", args.actual_target_distance_m)
        if args.actual_target_distance_m <= 0.0:
            raise ValueError("--actual-target-distance-m 必须大于 0。")

    args.actual_geometry_source = (
        "user_recorded_actual_values"
        if actual_geometry_provided
        else "configured_values"
    )

    ensure_finite("--angle-window-deg", args.angle_window_deg)
    if args.angle_window_deg <= 0.0:
        raise ValueError("--angle-window-deg 必须大于 0。")

    ensure_finite("--distance-gate-m", args.distance_gate_m)
    if args.distance_gate_m <= 0.0:
        raise ValueError("--distance-gate-m 必须大于 0，不能用 0 关闭距离筛选。")

    ensure_finite("--outlier-error-m", args.outlier_error_m)
    if args.outlier_error_m < 0.0:
        raise ValueError("--outlier-error-m 不能小于 0。")

    ensure_finite("--settle-seconds", args.settle_seconds)
    if args.settle_seconds < 0.0:
        raise ValueError("--settle-seconds 不能小于 0。")

    if args.background_distance_m is not None:
        ensure_finite("--background-distance-m", args.background_distance_m)
        if args.background_distance_m <= 0.0:
            raise ValueError("--background-distance-m 必须大于 0。")

    if args.target_width_m is not None:
        ensure_finite("--target-width-m", args.target_width_m)
        if args.target_width_m <= 0.0:
            raise ValueError("--target-width-m 必须大于 0。")

    if args.target_height_m is not None:
        ensure_finite("--target-height-m", args.target_height_m)
        if args.target_height_m <= 0.0:
            raise ValueError("--target-height-m 必须大于 0。")


def validate_incidence_angle(name, value):
    """检查入射角取值范围。

    入射角定义为目标表面法线与雷达入射方向的夹角，要求满足
    0 <= angle < 90 deg。接近 90 deg 时目标几乎擦边入射，目标点会非常
    不稳定，因此脚本拒绝 90 deg 及以上取值。
    """

    ensure_finite(name, value)
    if value < 0.0 or value >= 90.0:
        raise ValueError(f"{name} 必须满足 0 <= angle < 90 deg。")


def print_overall_scene(args):
    """打印本次材质响应测试的总体配置。"""

    half_window = args.angle_window_deg / 2.0
    material_text = ", ".join(args.materials)

    print("\n=== 固定目标材质响应测试 ===")
    print("固定测试场景：雷达、目标距离、目标方向和入射角保持不变，只更换目标材料。")
    print("本脚本只从 LaserScan 话题采集数据，材料信息由命令行参数记录。")
    print(f"扫描话题: {args.scan_topic}")
    print(f"材料序列: {material_text}")
    print(f"计划目标距离: {args.target_distance_m:.3f} m")
    print(f"实测目标距离: {args.actual_target_distance_m:.3f} m")
    print(f"中心角: {args.center_angle_deg:.3f} deg")
    print(f"计划入射角: {args.incidence_angle_deg:.3f} deg")
    print(f"实测入射角: {args.actual_incidence_angle_deg:.3f} deg")
    print(f"角度 ROI: 中心角 ± {half_window:.3f} deg")
    print(f"目标距离筛选: 目标距离 ± {args.distance_gate_m:.3f} m")
    if args.outlier_error_m > 0.0:
        print(f"异常帧误差阈值: {args.outlier_error_m:.3f} m")
    else:
        print("异常帧误差阈值: 已关闭")
    print(f"每组计划采集帧数: {args.frames}")
    print(f"每组最长等待时间: {args.timeout:.3f} s")


def material_condition(args, index):
    """根据参数生成单个材料条件的元数据字典。

    这些字段会同时写入汇总 CSV 和逐帧 CSV，保证后续复查时能知道每组
    数据对应的材料、样件、表面状态和几何布置。
    """

    return {
        "material_label": args.materials[index],
        "material_group": args.material_groups[index],
        "material_description": args.material_descriptions[index],
        "material_sample_id": args.material_sample_ids[index],
        "surface_condition": args.surface_conditions[index],
        "background_distance_m": args.background_distance_m,
        "planned_incidence_angle_deg": args.incidence_angle_deg,
        "actual_incidence_angle_deg": args.actual_incidence_angle_deg,
        "configured_target_distance_m": args.target_distance_m,
        "actual_target_distance_m": args.actual_target_distance_m,
        "actual_geometry_source": args.actual_geometry_source,
        "center_angle_deg": args.center_angle_deg,
        "target_width_m": args.target_width_m,
        "target_height_m": args.target_height_m,
    }


def prompt_for_material(index, total, condition, args):
    """提示测试人员更换当前材料，并等待确认。

    脚本无法自动知道目标材料是否已经换好、距离是否保持不变、表面是否
    稳定。因此每种材料采集前都暂停，要求测试人员完成场景设置后再按
    Enter。
    """

    if args.auto_confirm:
        return "start"

    half_window = args.angle_window_deg / 2.0

    while True:
        print("\n=== 材料设置提示 ===")
        print(f"当前测试组: {index}/{total}")
        print(f"材料标签: {condition['material_label']}")
        print(f"材料类别: {condition['material_group']}")
        if condition["material_sample_id"]:
            print(f"样件编号: {condition['material_sample_id']}")
        if condition["surface_condition"]:
            print(f"表面状态: {condition['surface_condition']}")
        print("")
        print("摆放和采集要求：")
        print("1. 保持雷达位置不变。")
        print("2. 只更换目标材料，目标距离和目标方向保持不变。")
        print(
            "3. 目标表面实测距离保持为: "
            f"{args.actual_target_distance_m:.3f} m。"
        )
        print(f"4. 目标中心方向保持为: {args.center_angle_deg:.3f} deg。")
        print(
            "5. 目标表面实测入射角保持为: "
            f"{args.actual_incidence_angle_deg:.3f} deg。"
        )
        print(
            "6. 清空目标角度窗口内的其他障碍物："
            f"{args.center_angle_deg:.3f} deg ± {half_window:.3f} deg。"
        )
        print("7. 材料、目标和背景稳定后，再开始采集。")
        print("")
        print("操作：直接按 Enter 开始采集；输入 r 重新显示提示；")
        print("      输入 q 结束测试。")

        try:
            choice = input("> ").strip().lower()
        except EOFError:
            print("未检测到交互输入，自动开始采集。")
            return "start"

        if choice == "":
            return "start"
        if choice == "r":
            continue
        if choice == "q":
            return "quit"

        print("输入无效，请重新选择。")


def print_condition_result(summary):
    """在终端打印单个材料条件的快速测试结果。"""

    print("\n=== 当前材料测试结果 ===")
    print(f"material_label: {summary['material_label']}")
    print(f"material_group: {summary['material_group']}")
    print(f"status: {summary['status']}")
    print(f"received_frames: {summary['received_frames']}")
    print(f"valid_frames: {summary['valid_frames']}")
    print(f"no_roi_frames: {summary['no_roi_frames']}")
    print(f"gate_rejected_frames: {summary['gate_rejected_frames']}")
    print(f"invalid_scan_metadata_frames: {summary['invalid_scan_metadata_frames']}")
    print(f"valid_frame_rate: {summary['valid_frame_rate']:.3f}")
    print(f"no_target_frame_rate: {summary['no_target_frame_rate']:.3f}")
    print(
        "error_outlier_frame_rate: "
        f"{summary['error_outlier_frame_rate']:.3f}"
    )
    print(f"abnormal_frame_rate: {summary['abnormal_frame_rate']:.3f}")

    if summary["valid_frames"] > 0:
        print(f"mean_distance_m: {format_optional(summary['mean_distance_m'])}")
        print(f"mean_error_m: {format_optional(summary['mean_error_m'])}")
        print(f"rmse_m: {format_optional(summary['rmse_m'])}")
        print(
            "p95_abs_error_m: "
            f"{format_optional(summary['p95_abs_error_m'])}"
        )
        print(
            "p99_abs_error_m: "
            f"{format_optional(summary['p99_abs_error_m'])}"
        )

    if summary["notes"]:
        print(f"notes: {summary['notes']}")


def add_run_metadata(summary, run_time, args):
    """给单组汇总结果补充本次运行的全局配置。"""

    summary.update({
        "run_time": run_time,
        "scan_topic": args.scan_topic,
        "angle_window_deg": args.angle_window_deg,
        "distance_gate_m": args.distance_gate_m,
        "distance_gate_enabled": True,
        "outlier_error_m": args.outlier_error_m,
        "timeout_s": args.timeout,
    })


def write_summary_md(path, run_time, args, summaries, material_csv, frame_csv):
    """生成面向人工阅读的 Markdown 材质响应测试摘要。"""

    run_status, run_status_note = summarize_run_status(summaries, "材质响应")

    with path.open("w", encoding="utf-8") as summary_file:
        summary_file.write("# 材质响应测试结果\n\n")

        summary_file.write("## 0. 测试状态\n\n")
        summary_file.write(f"- 测试状态: **{run_status}**\n")
        summary_file.write(f"- 状态说明: {run_status_note}\n")
        summary_file.write(
            "- 判定说明: 当前脚本仅输出不同材料条件下的统计指标，不自动给出通过或失败结论。\n"
        )

        summary_file.write("\n## 1. 测试场景\n\n")
        summary_file.write(
            "本次测试固定雷达位置、目标距离、目标中心方向和目标表面入射角，"
            "依次更换目标材料。程序从指定 LaserScan 话题采集扫描帧，并统计"
            "不同材料下的目标有效帧率、测距误差、无目标帧比例和异常帧比例。\n"
        )

        summary_file.write("\n## 2. 基本配置\n\n")
        summary_file.write(f"- 测试时间: {run_time}\n")
        summary_file.write(f"- 扫描话题: `{args.scan_topic}`\n")
        summary_file.write(f"- 计划目标距离: {args.target_distance_m:.3f} m\n")
        summary_file.write(
            f"- 实测目标距离: {args.actual_target_distance_m:.3f} m\n"
        )
        summary_file.write(f"- 中心角: {args.center_angle_deg:.3f} deg\n")
        summary_file.write(f"- 计划入射角: {args.incidence_angle_deg:.3f} deg\n")
        summary_file.write(
            f"- 实测入射角: {args.actual_incidence_angle_deg:.3f} deg\n"
        )
        if args.actual_geometry_source == "configured_values":
            summary_file.write(
                "- 几何记录说明: 未提供单独实测值，实测距离/入射角字段由配置值填充。\n"
            )
        summary_file.write(
            f"- 角度窗口总宽度: {args.angle_window_deg:.3f} deg\n"
        )
        summary_file.write(
            f"- 目标距离筛选窗口: 目标距离 ± {args.distance_gate_m:.3f} m\n"
        )
        if args.outlier_error_m > 0.0:
            summary_file.write(
                f"- 异常帧误差阈值: {args.outlier_error_m:.3f} m\n"
            )
        else:
            summary_file.write("- 异常帧误差阈值: 已关闭\n")
        summary_file.write(f"- 每组计划采集帧数: {args.frames}\n")
        summary_file.write(f"- 每组最长等待时间: {args.timeout:.3f} s\n")

        summary_file.write("\n## 3. 材料条件统计\n\n")
        summary_file.write(
            "| 序号 | 材料 | 类别 | 状态 | 接收帧数 | 有效帧数 | "
            "无ROI帧 | 门限排除帧 | 元数据无效帧 | 有效帧率 | 无目标帧率 | "
            "误差异常帧率 | 总异常帧率 | 平均误差 m | RMSE m | "
            "P95绝对误差 m | P99绝对误差 m | 备注 |\n"
        )
        summary_file.write(
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
        )

        for summary in summaries:
            summary_file.write(
                f"| {summary['test_index']} "
                f"| {markdown_cell(summary['material_label'])} "
                f"| {markdown_cell(summary['material_group'])} "
                f"| {summary['status']} "
                f"| {summary['received_frames']} "
                f"| {summary['valid_frames']} "
                f"| {summary['no_roi_frames']} "
                f"| {summary['gate_rejected_frames']} "
                f"| {summary['invalid_scan_metadata_frames']} "
                f"| {summary['valid_frame_rate']:.3f} "
                f"| {summary['no_target_frame_rate']:.3f} "
                f"| {summary['error_outlier_frame_rate']:.3f} "
                f"| {summary['abnormal_frame_rate']:.3f} "
                f"| {format_optional(summary['mean_error_m'])} "
                f"| {format_optional(summary['rmse_m'])} "
                f"| {format_optional(summary['p95_abs_error_m'])} "
                f"| {format_optional(summary['p99_abs_error_m'])} "
                f"| {markdown_cell(summary['notes'])} |\n"
            )

        summary_file.write("\n## 4. 结果解读建议\n\n")
        summary_file.write(
            "应重点比较不同材料条件下的有效帧率、无目标帧率、RMSE、P95/P99 "
            "绝对误差和总异常帧率。总异常帧包括无目标帧、误差异常帧和扫描"
            "元数据无效帧；误差异常帧只统计已经识别到目标但绝对误差超过"
            "阈值的帧。透明、镜面、强吸收或高反材料可能导致目标点减少、"
            "距离门限被背景点替代或误差分布变宽，应结合逐帧 CSV 中的 ROI "
            "点数和最近 ROI 距离复查。\n"
        )

        summary_file.write("\n## 5. 输出文件\n\n")
        summary_file.write(f"- 材料条件统计: `{material_csv}`\n")
        summary_file.write(f"- 逐帧统计: `{frame_csv}`\n")


def main():
    """脚本主入口。

    主流程包括：解析参数、创建结果目录、初始化 ROS 2 节点、按材料条件
    采样、统计单个材料结果、写出 CSV 和 Markdown。
    """

    args = parse_args()
    run_time = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    label = safe_label(args.test_label)
    result_dir_name = f"{run_time}_{label}" if label else run_time
    result_dir = Path(args.output_dir) / result_dir_name
    result_dir.mkdir(parents=True, exist_ok=True)

    summary_md = result_dir / "summary.md"
    material_csv = result_dir / "material_summary.csv"
    frame_csv = result_dir / "frame_metrics.csv"

    print_overall_scene(args)
    print(f"\n结果将保存到: {result_dir}")

    rclpy.init()
    node = MaterialResponseSampler(args.scan_topic)

    summaries = []
    all_frame_rows = []

    try:
        total = len(args.materials)
        for zero_based_index in range(total):
            test_index = zero_based_index + 1
            condition = material_condition(args, zero_based_index)
            action = prompt_for_material(test_index, total, condition, args)

            if action == "quit":
                print("收到退出指令，结束后续材料测试。")
                break

            if args.settle_seconds > 0.0:
                print(f"等待材料和目标稳定: {args.settle_seconds:.1f} s")
                time.sleep(args.settle_seconds)

            print(
                f"开始采集第 {test_index} 组，"
                f"材料 {condition['material_label']}..."
            )
            messages = collect_messages(node, args.frames, args.timeout)
            summary, frame_rows = analyze_condition(
                messages,
                condition,
                args,
                test_index,
            )
            add_run_metadata(summary, run_time, args)
            summaries.append(summary)
            all_frame_rows.extend(frame_rows)
            print_condition_result(summary)

    except (KeyboardInterrupt, ExternalShutdownException):
        print("\n收到 Ctrl+C，停止采集并保存已有结果。")

    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()

    write_csv(material_csv, summaries, SUMMARY_FIELDS)
    write_csv(frame_csv, all_frame_rows, FRAME_FIELDS)
    write_summary_md(summary_md, run_time, args, summaries, material_csv, frame_csv)

    run_status, run_status_note = summarize_run_status(summaries, "材质响应")

    print("\n=== 测试结束 ===")
    print(f"run_status: {run_status}")
    print(f"run_status_note: {run_status_note}")
    print(f"summary_md: {summary_md}")
    print(f"material_summary_csv: {material_csv}")
    print(f"frame_metrics_csv: {frame_csv}")

    if run_status in ("NO_DATA", "DATA_INSUFFICIENT"):
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
