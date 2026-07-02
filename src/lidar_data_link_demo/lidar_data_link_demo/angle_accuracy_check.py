import argparse     # 解析命令行参数，例如 --angles、--frames 等。
import csv          # 写出 CSV 结果文件，便于后续用表格软件或脚本分析。
import math         # 提供角度换算、三角函数、平方根等数学计算。
import statistics   # 提供 mean、median、stdev 等基础统计函数。
import sys          # 用于在脚本入口处返回 main() 的退出码。
import time         # 使用单调时钟控制采样超时和稳定等待时间。
from datetime import datetime       # 生成带时间戳的结果目录名。
from pathlib import Path            # 跨平台拼接和创建结果目录。

import rclpy
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data       # 传感器数据常用 QoS。
from sensor_msgs.msg import LaserScan               # ROS 2 标准 2D 雷达消息。


# 角度测量准确性测试默认采用 5 个方位角。
# 该测试只评估目标角度读数是否接近人工设置角度，不做遮挡区分析，
# 也不估计整体安装偏角。
DEFAULT_ANGLES_DEG = [-90.0, -45.0, 0.0, 45.0, 90.0]

# 辅助距离统计与 range_accuracy_check.py 保持一致。
# 先取距离较小的一批目标点，再取这批近距离点的中位数。
NEAR_DISTANCE_RATIO = 0.10
NEAR_DISTANCE_MIN_COUNT = 3


def stamp_to_sec(stamp):
    """把 ROS 2 消息时间戳转换成秒。

    LaserScan.header.stamp 由 sec 和 nanosec 两部分组成。写入逐帧 CSV 时，
    转成一个浮点秒数更方便观察相邻帧时间和后续画图分析。
    """

    return stamp.sec + stamp.nanosec * 1e-9


def format_optional(value, digits=6):
    """把可能为空的统计值格式化成适合写入 CSV/Markdown 的字符串。

    如果某个角度点没有任何有效目标帧，则平均角度、RMSE、P95 等统计量
    没有数学意义，会用 None 表示。写文件时将 None 写成空字符串，
    可以让结果表格更清晰。
    """

    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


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


def percentile(values, percent):
    """计算线性插值百分位数，用于统计 P95/P99 绝对角度误差。

    百分位数用于描述误差尾部表现。相比最大误差，P95/P99 对单个偶发
    异常点不那么敏感，因此更适合写入正式测试报告。
    """

    if not values:
        return None

    sorted_values = sorted(values)
    if len(sorted_values) == 1:
        return sorted_values[0]

    # 采用 [0, len - 1] 区间上的线性插值位置。
    rank = (percent / 100.0) * (len(sorted_values) - 1)
    low_index = int(math.floor(rank))
    high_index = int(math.ceil(rank))

    if low_index == high_index:
        return sorted_values[low_index]

    # rank 位于两个样本之间时，根据小数部分做线性插值。
    weight = rank - low_index
    return (
        sorted_values[low_index] * (1.0 - weight)
        + sorted_values[high_index] * weight
    )


def circular_angle_diff(angle_rad, center_rad):
    """计算两个角度的最短差值，并规范到 [-pi, pi]。

    角度是环形量。若直接相减，179 deg 和 -179 deg 会被错误地认为相差
    358 deg。使用 atan2(sin, cos) 可以得到真正的最短角度差。
    """

    return math.atan2(
        math.sin(angle_rad - center_rad),
        math.cos(angle_rad - center_rad),
    )


def normalize_angle_rad(angle_rad):
    """把任意弧度角规范到 [-pi, pi]。

    该函数用于把通过真实角度加误差得到的测量角度整理回常用角度范围。
    """

    return math.atan2(math.sin(angle_rad), math.cos(angle_rad))


def normalize_angle_deg(angle_deg):
    """把任意角度值规范到 [-180 deg, 180 deg]。

    LaserScan 中的角度字段通常以弧度表示，但测试报告更适合用度显示。
    """

    return math.degrees(normalize_angle_rad(math.radians(angle_deg)))


def safe_label(label):
    """把测试标签整理成适合放入目录名的字符串。

    目录名中只保留字母、数字、短横线和下划线；其他字符替换为下划线。
    这样可以避免空格、中文标点或特殊符号造成路径处理问题。
    """

    cleaned = []
    for char in label:
        if char.isalnum() or char in ("-", "_"):
            cleaned.append(char)
        else:
            cleaned.append("_")
    return "".join(cleaned).strip("_")


def validate_args(args):
    """检查和整理命令行参数。

    角度准确性测试需要至少一个真实角度。帧数、超时时间、目标距离、
    角度窗口和距离筛选窗口也必须处于合理范围，避免生成误导性结果。
    """

    if not args.angles:
        raise ValueError("至少需要 1 个测试角度。")

    args.angles = [normalize_angle_deg(angle) for angle in args.angles]

    if args.frames <= 0:
        raise ValueError("--frames 必须大于 0。")

    if args.timeout <= 0.0:
        raise ValueError("--timeout 必须大于 0。")

    if args.target_distance_m <= 0.0:
        raise ValueError("--target-distance-m 必须大于 0。")

    if args.angle_window_deg <= 0.0:
        raise ValueError("--angle-window-deg 必须大于 0。")

    if args.distance_gate_m < 0.0:
        raise ValueError("--distance-gate-m 不能小于 0。")

    if args.settle_seconds < 0.0:
        raise ValueError("--settle-seconds 不能小于 0。")


class AngleAccuracySampler(Node):
    """角度测量准确性测试采样节点。

    节点只负责订阅 LaserScan 并在采样窗口内缓存消息。人工摆放目标板时，
    collecting 为 False，收到的消息不会被保存；开始某个角度点采集后，
    collecting 设置为 True，回调才会把 LaserScan 放入 scan_messages。
    """

    def __init__(self, scan_topic):
        """创建 LaserScan 订阅器。

        参数:
            scan_topic: 要订阅的扫描话题，例如 /real_scan 或 /scan。
        """

        super().__init__("angle_accuracy_checker")
        self.scan_messages = []
        self.collecting = False

        self.create_subscription(
            LaserScan,
            scan_topic,
            self.on_scan,
            qos_profile_sensor_data,
        )

    def reset(self):
        """清空当前角度点的消息缓存。

        每个角度点应独立统计。开始采集新角度点前，必须清掉上一组角度点
        的消息，避免旧数据混入当前角度误差统计。
        """

        self.scan_messages = []

    def on_scan(self, msg):
        """LaserScan 订阅回调。

        rclpy.spin_once() 处理到扫描消息时会触发本函数。只有 collecting
        为 True 时才保存消息，这样可以精确控制每个角度点的采样区间。
        """

        if self.collecting:
            self.scan_messages.append(msg)


def parse_args():
    """解析角度测量准确性测试的命令行参数。

    默认参数面向外部已发布的 LaserScan 话题 /scan 和固定距离目标板场景。默认测试
    -90、-45、0、45、90 五个角度；用户可以通过 --angles 输入更多角度。
    """

    parser = argparse.ArgumentParser(
        description="固定距离目标板角度测量准确性测试"
    )
    parser.add_argument(
        "--scan-topic",
        default="/scan",
        help="LaserScan 话题名，默认 /scan",
    )
    parser.add_argument(
        "--angles",
        type=float,
        nargs="+",
        default=DEFAULT_ANGLES_DEG,
        metavar="A",
        help="真实方位角序列，单位 deg；默认 -90 -45 0 45 90",
    )
    parser.add_argument(
        "--target-distance-m",
        type=float,
        default=1.0,
        help="目标板到雷达中心的真实距离，单位 m，默认 1.0",
    )
    parser.add_argument(
        "--frames",
        type=int,
        default=100,
        help="每个角度点计划采集的 LaserScan 帧数，默认 100",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=25.0,
        help="每个角度点最长采样等待时间，单位 s，默认 25",
    )
    parser.add_argument(
        "--angle-window-deg",
        type=float,
        default=10.0,
        help="角度 ROI 总宽度，默认 10 deg，即真实角度左右各 5 deg",
    )
    parser.add_argument(
        "--distance-gate-m",
        type=float,
        default=0.30,
        help="目标距离筛选半宽，默认目标距离 ±0.30 m",
    )
    parser.add_argument(
        "--settle-seconds",
        type=float,
        default=1.0,
        help="人工摆放目标后等待稳定的时间，单位 s，默认 1",
    )
    parser.add_argument(
        "--output-dir",
        default="results/angle_accuracy",
        help="结果输出根目录，默认 results/angle_accuracy",
    )
    parser.add_argument(
        "--test-label",
        default="angle_accuracy",
        help="结果目录标签，默认 angle_accuracy",
    )
    parser.add_argument(
        "--auto-confirm",
        action="store_true",
        help="自动确认每个角度点，适合非交互环境或脚本化测试",
    )

    args = parser.parse_args()
    validate_args(args)
    return args


def print_overall_scene(args):
    """打印本次角度准确性测试的总体配置。

    这部分信息在采样开始前显示，帮助测试人员确认话题、真实角度序列、
    目标距离、角度窗口和距离筛选窗口是否符合当前实物场景。
    """

    half_window = args.angle_window_deg / 2.0
    angles_text = ", ".join(f"{value:.3f} deg" for value in args.angles)

    print("\n=== 固定距离目标板角度测量准确性测试 ===")
    print("固定测试场景：雷达固定不动，目标板保持同一距离，只改变方位角。")
    print("本脚本只统计角度测量误差，不做遮挡区分析，也不估计整体安装偏角。")
    print(f"扫描话题: {args.scan_topic}")
    print(f"测试角度序列: {angles_text}")
    print(f"目标距离: {args.target_distance_m:.3f} m")
    print(f"角度搜索窗口: 真实角度 ± {half_window:.3f} deg")
    print(f"目标距离筛选: 目标距离 ± {args.distance_gate_m:.3f} m")
    print(f"每组计划采集帧数: {args.frames}")
    print(f"每组最长等待时间: {args.timeout:.3f} s")


def prompt_for_angle(index, total, true_angle_deg, args):
    """提示测试人员摆放目标板，并等待确认。

    角度测试依赖人工把目标板放到指定真实方位角。脚本无法自动知道目标
    是否已对准、是否稳定、真实角度是否量准，因此每个角度点采样前都
    暂停，由测试人员确认后再开始采集。
    """

    if args.auto_confirm:
        return "start"

    half_window = args.angle_window_deg / 2.0

    while True:
        print("\n=== 场景设置提示 ===")
        print(f"当前测试组: {index}/{total}")
        print(f"请将目标板设置到方位角: {true_angle_deg:.3f} deg")
        print(f"请保持目标距离: {args.target_distance_m:.3f} m")
        print("")
        print("摆放要求：")
        print("1. 保持雷达固定不动。")
        print("2. 目标板中心应位于指定方位角方向。")
        print("3. 目标板到雷达中心的距离保持为设定目标距离。")
        print("4. 目标板中心高度应与雷达扫描平面一致。")
        print("5. 目标板表面尽量朝向雷达，减少斜入射带来的边缘误差。")
        print(
            "6. 清空角度搜索窗口内的其他障碍物："
            f"{true_angle_deg:.3f} deg ± {half_window:.3f} deg。"
        )
        print("7. 摆放完成并等待目标板稳定后，再开始采集。")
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


def collect_messages(node, frames, timeout):
    """收集单个角度点的 LaserScan 消息。

    采集有两个停止条件：一是收到 frames 指定的帧数；二是达到 timeout
    指定的最长等待时间。循环内部通过 rclpy.spin_once() 处理 ROS 2
    回调，真正收到扫描消息时 on_scan() 会把消息缓存起来。
    """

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


def extract_target_points(msg, true_angle_deg, args):
    """从单帧 LaserScan 中提取目标板相关点。

    提取过程分两层：
    1. 角度 ROI：只保留真实方位角附近的小角度窗口内的有限距离点。
    2. 距离门限：在 ROI 内只保留接近目标距离的点。

    返回的 target_angles_deg 和 target_ranges 一一对应，分别用于估计
    单帧目标角度和辅助检查目标距离是否设置合理。
    """

    true_angle_rad = math.radians(true_angle_deg)
    half_window_rad = math.radians(args.angle_window_deg / 2.0)

    roi_count = 0
    target_angles_deg = []
    target_ranges = []

    for index, distance in enumerate(msg.ranges):
        # inf、nan、低于 range_min 或高于 range_max 的点都不参与统计。
        if not math.isfinite(distance):
            continue
        if distance < msg.range_min or distance > msg.range_max:
            continue

        # LaserScan 第 index 个距离点的角度由 angle_min 和 angle_increment 决定。
        angle_rad = msg.angle_min + msg.angle_increment * index
        angle_offset_rad = circular_angle_diff(angle_rad, true_angle_rad)

        if abs(angle_offset_rad) > half_window_rad:
            continue

        roi_count += 1

        # distance_gate_m 为 0 时关闭距离筛选，只使用角度 ROI。
        if args.distance_gate_m > 0.0:
            if abs(distance - args.target_distance_m) > args.distance_gate_m:
                continue

        target_angles_deg.append(math.degrees(normalize_angle_rad(angle_rad)))
        target_ranges.append(distance)

    return roi_count, target_angles_deg, target_ranges


def estimate_frame_angle(true_angle_deg, target_angles_deg):
    """根据单帧目标点角度估计目标测量角度。

    目标板具有一定宽度，一帧中可能包含多个目标点。这里不直接对绝对角度
    求中位数，而是先计算每个目标点相对真实角度的环形角度差，再取差值
    中位数。这样可以正确处理 -180/180 deg 附近的角度边界。
    """

    true_angle_rad = math.radians(true_angle_deg)
    angle_offsets_deg = [
        math.degrees(circular_angle_diff(math.radians(angle), true_angle_rad))
        for angle in target_angles_deg
    ]
    median_offset_deg = statistics.median(angle_offsets_deg)
    measured_angle_deg = normalize_angle_deg(true_angle_deg + median_offset_deg)
    angle_error_deg = median_offset_deg
    abs_angle_error_deg = abs(angle_error_deg)

    return measured_angle_deg, angle_error_deg, abs_angle_error_deg


def analyze_angle(messages, true_angle_deg, args, test_index):
    """分析单个真实角度点的逐帧角度误差和汇总统计。

    每一帧先提取目标点，再用目标点角度的中位数作为该帧测量角度。
    之后计算角度误差、绝对角度误差，并汇总平均误差、标准差、
    RMSE、P95/P99 等指标。
    """

    frame_rows = []
    measured_angles = []
    measured_distances = []
    angle_errors = []
    abs_angle_errors = []
    roi_counts = []
    target_counts = []

    for frame_index, msg in enumerate(messages):
        roi_count, target_angles_deg, target_ranges = extract_target_points(
            msg,
            true_angle_deg,
            args,
        )
        target_count = len(target_angles_deg)

        roi_counts.append(roi_count)
        target_counts.append(target_count)

        measured_angle_deg = None
        measured_distance_m = None
        angle_error_deg = None
        abs_angle_error_deg = None
        status = "no_target_points"

        if target_angles_deg:
            measured_angle_deg, angle_error_deg, abs_angle_error_deg = (
                estimate_frame_angle(true_angle_deg, target_angles_deg)
            )
            measured_distance_m = estimate_frame_distance(target_ranges)

            measured_angles.append(measured_angle_deg)
            measured_distances.append(measured_distance_m)
            angle_errors.append(angle_error_deg)
            abs_angle_errors.append(abs_angle_error_deg)
            status = "valid"

        frame_rows.append({
            "test_index": test_index,
            "true_angle_deg": true_angle_deg,
            "frame_index": frame_index,
            "stamp_s": stamp_to_sec(msg.header.stamp),
            "roi_valid_count": roi_count,
            "target_valid_count": target_count,
            "measured_angle_deg": measured_angle_deg,
            "measured_distance_m": measured_distance_m,
            "angle_error_deg": angle_error_deg,
            "abs_angle_error_deg": abs_angle_error_deg,
            "status": status,
        })

    valid_frames = len(angle_errors)
    received_frames = len(messages)
    valid_frame_rate = (
        valid_frames / received_frames
        if received_frames > 0
        else 0.0
    )

    mean_angle_error = (
        statistics.mean(angle_errors)
        if angle_errors
        else None
    )
    mean_measured_angle = (
        normalize_angle_deg(true_angle_deg + mean_angle_error)
        if mean_angle_error is not None
        else None
    )
    rmse_angle_error = (
        math.sqrt(statistics.mean([value * value for value in angle_errors]))
        if angle_errors
        else None
    )

    summary = {
        "test_index": test_index,
        "status": "valid" if valid_frames > 0 else "no_valid_frames",
        "true_angle_deg": true_angle_deg,
        "target_distance_m": args.target_distance_m,
        "requested_frames": args.frames,
        "received_frames": received_frames,
        "valid_frames": valid_frames,
        "valid_frame_rate": valid_frame_rate,
        "mean_measured_angle_deg": mean_measured_angle,
        "mean_measured_distance_m": (
            statistics.mean(measured_distances)
            if measured_distances
            else None
        ),
        "mean_angle_error_deg": mean_angle_error,
        "std_angle_error_deg": (
            statistics.stdev(angle_errors)
            if len(angle_errors) >= 2
            else None
        ),
        "rmse_angle_error_deg": rmse_angle_error,
        "p95_abs_angle_error_deg": percentile(abs_angle_errors, 95),
        "p99_abs_angle_error_deg": percentile(abs_angle_errors, 99),
        "min_angle_error_deg": min(angle_errors) if angle_errors else None,
        "max_angle_error_deg": max(angle_errors) if angle_errors else None,
        "mean_roi_valid_count": statistics.mean(roi_counts) if roi_counts else None,
        "mean_target_valid_count": (
            statistics.mean(target_counts)
            if target_counts
            else None
        ),
        "notes": build_notes(received_frames, valid_frames, args),
    }

    return summary, frame_rows


def build_notes(received_frames, valid_frames, args):
    """生成单个角度点的备注信息。

    备注会写入 angle_summary.csv 和 summary.md，用于快速解释某个角度点
    为什么没有有效结果，例如没有收到扫描数据或目标筛选窗口内没有点。
    """

    notes = []

    if received_frames == 0:
        notes.append("未收到扫描数据")
        return "；".join(notes)

    if received_frames < args.frames:
        notes.append("未在超时时间内采满计划帧数")

    if valid_frames == 0:
        notes.append("目标角度窗口和距离筛选窗口内没有有效点")

    return "；".join(notes)


def print_angle_result(summary):
    """在终端打印单个角度点的快速测试结果。"""

    print("\n=== 当前角度测试结果 ===")
    print(f"true_angle_deg: {summary['true_angle_deg']:.3f}")
    print(f"status: {summary['status']}")
    print(f"received_frames: {summary['received_frames']}")
    print(f"valid_frames: {summary['valid_frames']}")
    print(f"valid_frame_rate: {summary['valid_frame_rate']:.3f}")

    if summary["valid_frames"] > 0:
        print(
            "mean_measured_angle_deg: "
            f"{format_optional(summary['mean_measured_angle_deg'])}"
        )
        print(
            "mean_angle_error_deg: "
            f"{format_optional(summary['mean_angle_error_deg'])}"
        )
        print(
            "std_angle_error_deg: "
            f"{format_optional(summary['std_angle_error_deg'])}"
        )
        print(
            "rmse_angle_error_deg: "
            f"{format_optional(summary['rmse_angle_error_deg'])}"
        )
        print(
            "p95_abs_angle_error_deg: "
            f"{format_optional(summary['p95_abs_angle_error_deg'])}"
        )
        print(
            "p99_abs_angle_error_deg: "
            f"{format_optional(summary['p99_abs_angle_error_deg'])}"
        )

    if summary["notes"]:
        print(f"notes: {summary['notes']}")


def write_angle_summary_csv(path, summaries):
    """写出每个角度点一行的汇总结果 CSV。"""

    fields = [
        "test_index",
        "status",
        "true_angle_deg",
        "target_distance_m",
        "requested_frames",
        "received_frames",
        "valid_frames",
        "valid_frame_rate",
        "mean_measured_angle_deg",
        "mean_measured_distance_m",
        "mean_angle_error_deg",
        "std_angle_error_deg",
        "rmse_angle_error_deg",
        "p95_abs_angle_error_deg",
        "p99_abs_angle_error_deg",
        "min_angle_error_deg",
        "max_angle_error_deg",
        "mean_roi_valid_count",
        "mean_target_valid_count",
        "notes",
    ]

    with path.open("w", newline="", encoding="utf-8") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=fields)
        writer.writeheader()
        for summary in summaries:
            row = {}
            for field in fields:
                row[field] = format_optional(summary[field])
            writer.writerow(row)


def write_frame_metrics_csv(path, frame_rows):
    """写出逐帧统计 CSV，用于复查异常角度点。"""

    fields = [
        "test_index",
        "true_angle_deg",
        "frame_index",
        "stamp_s",
        "roi_valid_count",
        "target_valid_count",
        "measured_angle_deg",
        "measured_distance_m",
        "angle_error_deg",
        "abs_angle_error_deg",
        "status",
    ]

    with path.open("w", newline="", encoding="utf-8") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=fields)
        writer.writeheader()
        for frame_row in frame_rows:
            row = {}
            for field in fields:
                row[field] = format_optional(frame_row[field])
            writer.writerow(row)


def write_summary_md(path, run_time, args, summaries, angle_csv, frame_csv):
    """生成面向人工阅读的 Markdown 角度准确性测试摘要。"""

    with path.open("w", encoding="utf-8") as summary_file:
        summary_file.write("# 角度测量准确性测试结果\n\n")

        summary_file.write("## 1. 测试场景\n\n")
        summary_file.write(
            "本次测试采用固定距离目标板场景。雷达保持固定，目标板保持"
            "同一目标距离，并依次摆放到多个指定方位角。测试程序在每个"
            "角度点采集固定数量的 LaserScan 帧，并统计目标测量角度与"
            "人工设置角度之间的误差。\n\n"
        )
        summary_file.write(
            "本测试只评价角度测量准确性，不分析结构遮挡区，"
            "也不估计整体安装偏角。\n"
        )

        summary_file.write("\n## 2. 基本配置\n\n")
        summary_file.write(f"- 测试时间: {run_time}\n")
        summary_file.write(f"- 扫描话题: `{args.scan_topic}`\n")
        summary_file.write(
            "- 测试角度序列: "
            + ", ".join(f"{value:.3f} deg" for value in args.angles)
            + "\n"
        )
        summary_file.write(f"- 目标距离: {args.target_distance_m:.3f} m\n")
        summary_file.write(f"- 每组计划采集帧数: {args.frames}\n")
        summary_file.write(f"- 每组最长等待时间: {args.timeout:.3f} s\n")
        summary_file.write(
            f"- 角度窗口总宽度: {args.angle_window_deg:.3f} deg\n"
        )
        summary_file.write(
            f"- 目标距离筛选窗口: 目标距离 ± {args.distance_gate_m:.3f} m\n"
        )

        summary_file.write("\n## 3. 角度点统计\n\n")
        summary_file.write(
            "| 序号 | 真实角度 deg | 状态 | 接收帧数 | 有效帧数 | "
            "有效帧率 | 平均测量角度 deg | 平均角度误差 deg | "
            "角度 RMSE deg | P95绝对角度误差 deg | P99绝对角度误差 deg | 备注 |\n"
        )
        summary_file.write(
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
        )

        for summary in summaries:
            summary_file.write(
                f"| {summary['test_index']} "
                f"| {summary['true_angle_deg']:.3f} "
                f"| {summary['status']} "
                f"| {summary['received_frames']} "
                f"| {summary['valid_frames']} "
                f"| {summary['valid_frame_rate']:.3f} "
                f"| {format_optional(summary['mean_measured_angle_deg'])} "
                f"| {format_optional(summary['mean_angle_error_deg'])} "
                f"| {format_optional(summary['rmse_angle_error_deg'])} "
                f"| {format_optional(summary['p95_abs_angle_error_deg'])} "
                f"| {format_optional(summary['p99_abs_angle_error_deg'])} "
                f"| {summary['notes']} |\n"
            )

        summary_file.write("\n## 4. 输出文件\n\n")
        summary_file.write(f"- 角度点统计: `{angle_csv.name}`\n")
        summary_file.write(f"- 逐帧统计: `{frame_csv.name}`\n")


def main():
    """脚本主入口。

    主流程包括：解析参数、创建结果目录、初始化 ROS 2 节点、按角度点
    采样、统计单角度结果、写出 CSV 和 Markdown。
    """

    args = parse_args()
    run_time = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    label = safe_label(args.test_label)
    result_dir_name = f"{run_time}_{label}" if label else run_time
    result_dir = Path(args.output_dir) / result_dir_name
    result_dir.mkdir(parents=True, exist_ok=True)

    summary_md = result_dir / "summary.md"
    angle_csv = result_dir / "angle_summary.csv"
    frame_csv = result_dir / "frame_metrics.csv"

    print_overall_scene(args)
    print(f"\n结果将保存到: {result_dir}")

    rclpy.init()
    node = AngleAccuracySampler(args.scan_topic)

    summaries = []
    all_frame_rows = []

    try:
        total = len(args.angles)
        for test_index, true_angle_deg in enumerate(args.angles, start=1):
            action = prompt_for_angle(test_index, total, true_angle_deg, args)

            if action == "quit":
                print("收到退出指令，结束后续角度测试。")
                break

            if args.settle_seconds > 0.0:
                print(f"等待目标稳定: {args.settle_seconds:.1f} s")
                time.sleep(args.settle_seconds)

            print(
                f"开始采集第 {test_index} 组，"
                f"真实角度 {true_angle_deg:.3f} deg..."
            )
            messages = collect_messages(node, args.frames, args.timeout)
            summary, frame_rows = analyze_angle(
                messages,
                true_angle_deg,
                args,
                test_index,
            )
            summaries.append(summary)
            all_frame_rows.extend(frame_rows)
            print_angle_result(summary)

    except (KeyboardInterrupt, ExternalShutdownException):
        print("\n收到 Ctrl+C，停止采集并保存已有结果。")

    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()

    write_angle_summary_csv(angle_csv, summaries)
    write_frame_metrics_csv(frame_csv, all_frame_rows)
    write_summary_md(summary_md, run_time, args, summaries, angle_csv, frame_csv)

    print("\n=== 测试结束 ===")
    print(f"summary_md: {summary_md}")
    print(f"angle_summary_csv: {angle_csv}")
    print(f"frame_metrics_csv: {frame_csv}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
