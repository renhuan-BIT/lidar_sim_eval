import argparse     # 解析命令行参数，例如 --distances、--frames 等。
import csv          # 写出 CSV 结果文件，便于后续用表格软件或脚本分析。
import math         # 提供角度换算、平方根、三角函数等数学计算。
import statistics   # 提供 mean、median、stdev 等基础统计函数。
import sys          # 用于在脚本入口处返回 main() 的退出码。
import time         # 使用单调时钟控制采样超时时间和稳定等待时间。
from datetime import datetime       # 生成带时间戳的结果目录名。
from pathlib import Path            # 跨平台拼接和创建结果目录。

import rclpy
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data       # 传感器数据常用 QoS。
from sensor_msgs.msg import LaserScan               # ROS 2 标准 2D 雷达消息。


# 近距离盲区测试默认采用 5 个距离点。
# 这些距离点应按由近到远排列，用于估计最小稳定检测距离。
# 用户可通过 --distances 输入更多距离点，例如 6 组或 7 组。
DEFAULT_DISTANCES = [0.10, 0.15, 0.20, 0.25, 0.30]

# 单帧距离估计口径与 range_accuracy_check.py 保持一致。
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

    有些距离点可能完全没有有效目标点，此时 mean、RMSE、P95 等统计量
    没有数学意义，会用 None 表示。写文件时将 None 写成空字符串，
    可以避免出现 Python 内部表示，报告也更清爽。
    """

    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def format_pass(value):
    """把布尔通过结果格式化为报告中容易阅读的 PASS/FAIL 字符串。"""

    return "PASS" if value else "FAIL"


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
    """计算线性插值百分位数，用于统计 P95/P99 绝对误差。

    百分位数可以描述误差尾部表现。相比最大误差，P95/P99 不会完全被
    单个偶发异常点支配，因此更适合写入测试报告。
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

    LaserScan 的角度可能跨越 -pi/pi 或 0/2pi 边界。直接相减会在边界附近
    出现很大的假差值，因此这里使用 atan2(sin, cos) 得到环形角度差。
    """

    return math.atan2(
        math.sin(angle_rad - center_rad),
        math.cos(angle_rad - center_rad),
    )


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

    近距离盲区测试需要按距离从近到远判断“最小稳定检测距离”。因此这里
    会把用户输入的距离排序，并检查距离、帧数、超时时间和判定阈值是否
    合理。发现明显错误时直接抛出 ValueError，避免生成误导性结果。
    """

    if not args.distances:
        raise ValueError("至少需要 1 个测试距离。")

    if any(distance <= 0.0 for distance in args.distances):
        raise ValueError("所有测试距离都必须大于 0。")

    args.distances = sorted(args.distances)

    if args.frames <= 0:
        raise ValueError("--frames 必须大于 0。")

    if args.timeout <= 0.0:
        raise ValueError("--timeout 必须大于 0。")

    if args.angle_window_deg <= 0.0:
        raise ValueError("--angle-window-deg 必须大于 0。")

    if args.distance_gate_m < 0.0:
        raise ValueError("--distance-gate-m 不能小于 0。")

    if args.min_valid_frame_rate < 0.0 or args.min_valid_frame_rate > 1.0:
        raise ValueError("--min-valid-frame-rate 必须位于 [0, 1]。")

    if args.max_rmse_m < 0.0:
        raise ValueError("--max-rmse-m 不能小于 0。")

    if args.required_consecutive_passes <= 0:
        raise ValueError("--required-consecutive-passes 必须大于 0。")


class NearBlindZoneSampler(Node):
    """近距离盲区测试采样节点。

    节点只负责订阅 LaserScan 并在采样窗口内缓存消息。人工摆放目标板时，
    collecting 为 False，收到的消息不会被保存；开始某个距离点采集后，
    collecting 设置为 True，回调才会把 LaserScan 放入 scan_messages。
    """

    def __init__(self, scan_topic):
        """创建 LaserScan 订阅器。

        参数:
            scan_topic: 要订阅的扫描话题，例如 /real_scan 或 /scan。
        """

        super().__init__("near_blind_zone_checker")
        self.scan_messages = []
        self.collecting = False

        self.create_subscription(
            LaserScan,
            scan_topic,
            self.on_scan,
            qos_profile_sensor_data,
        )

    def reset(self):
        """清空当前距离点的消息缓存。

        每个距离点应独立统计。开始采集新距离点前，必须清掉上一组距离点
        的消息，避免旧数据混入当前盲区判定。
        """

        self.scan_messages = []

    def on_scan(self, msg):
        """LaserScan 订阅回调。

        rclpy.spin_once() 处理到扫描消息时会触发本函数。只有 collecting
        为 True 时才保存消息，这样可以精确控制每个距离点的采样区间。
        """

        if self.collecting:
            self.scan_messages.append(msg)


def parse_args():
    """解析近距离盲区测试的命令行参数。

    默认参数面向外部已发布的 LaserScan 话题 /scan 和正前方平板目标场景。默认距离为
    5 组近距离点；用户可以通过 --distances 输入更多距离点，例如 6 组
    或 7 组。脚本会根据有效帧率、RMSE 和连续通过距离点数量估计最小
    稳定检测距离。
    """

    parser = argparse.ArgumentParser(
        description="正前方平板目标近距离盲区测试"
    )
    parser.add_argument(
        "--scan-topic",
        default="/scan",
        help="LaserScan 话题名，默认 /scan",
    )
    parser.add_argument(
        "--distances",
        type=float,
        nargs="+",
        default=DEFAULT_DISTANCES,
        metavar="D",
        help=(
            "测试距离序列，单位 m；默认 0.10 0.15 0.20 0.25 0.30，"
            "也可输入 6 组、7 组或更多距离"
        ),
    )
    parser.add_argument(
        "--frames",
        type=int,
        default=100,
        help="每个距离点计划采集的 LaserScan 帧数，默认 100",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=25.0,
        help="每个距离点最长采样等待时间，单位 s，默认 25",
    )
    parser.add_argument(
        "--center-angle-deg",
        type=float,
        default=0.0,
        help="目标板中心方向，单位 deg，默认 0 表示正前方",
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
        default=0.05,
        help="目标距离筛选半宽，默认真实距离 ±0.05 m",
    )
    parser.add_argument(
        "--settle-seconds",
        type=float,
        default=1.0,
        help="人工摆放目标后等待稳定的时间，单位 s，默认 1",
    )
    parser.add_argument(
        "--min-valid-frame-rate",
        type=float,
        default=0.90,
        help="距离点通过所需最小有效帧率，默认 0.90",
    )
    parser.add_argument(
        "--max-rmse-m",
        type=float,
        default=0.03,
        help="距离点通过所需最大 RMSE，单位 m，默认 0.03；设为 0 表示关闭",
    )
    parser.add_argument(
        "--required-consecutive-passes",
        type=int,
        default=2,
        help="估计盲区边界时要求连续通过的距离点数量，默认 2",
    )
    parser.add_argument(
        "--output-dir",
        default="results/near_blind_zone",
        help="结果输出根目录，默认 results/near_blind_zone",
    )
    parser.add_argument(
        "--test-label",
        default="near_blind_zone",
        help="结果目录标签，默认 near_blind_zone",
    )
    parser.add_argument(
        "--auto-confirm",
        action="store_true",
        help="自动确认每个距离点，适合非交互环境或脚本化测试",
    )

    args = parser.parse_args()
    validate_args(args)
    return args


def print_overall_scene(args):
    """打印本次盲区测试的总体配置。

    这部分信息在采样开始前显示，帮助测试人员确认话题、距离序列、角度
    窗口和通过阈值是否符合当前实物场景。
    """

    half_window = args.angle_window_deg / 2.0
    distances_text = ", ".join(f"{value:.3f} m" for value in args.distances)

    print("\n=== 正前方平板目标近距离盲区测试 ===")
    print("固定测试场景：雷达固定不动，目标板位于雷达正前方。")
    print("默认执行 5 个近距离点；若 --distances 输入更多距离，将全部测试。")
    print("脚本会从近到远判断目标是否稳定检出，并估计最小稳定检测距离。")
    print(f"扫描话题: {args.scan_topic}")
    print(f"测试距离序列: {distances_text}")
    print(
        f"目标角度窗口: {args.center_angle_deg:.3f} deg "
        f"± {half_window:.3f} deg"
    )
    print(f"每组计划采集帧数: {args.frames}")
    print(f"每组最长等待时间: {args.timeout:.3f} s")
    print(f"目标距离筛选: 真实距离 ± {args.distance_gate_m:.3f} m")
    print(f"有效帧率阈值: {args.min_valid_frame_rate:.3f}")
    if args.max_rmse_m > 0.0:
        print(f"RMSE 阈值: {args.max_rmse_m:.3f} m")
    else:
        print("RMSE 阈值: 已关闭")
    print(f"连续通过距离点数量: {args.required_consecutive_passes}")


def prompt_for_distance(index, total, true_distance, args):
    """提示测试人员摆放目标板，并等待确认。

    近距离盲区测试依赖人工把目标板放到指定距离。脚本无法自动知道目标
    是否已对准、是否稳定、真实距离是否量准，因此每个距离点采样前都
    暂停，由测试人员确认后再开始采集。
    """

    if args.auto_confirm:
        return "start"

    half_window = args.angle_window_deg / 2.0

    while True:
        print("\n=== 场景设置提示 ===")
        print(f"当前测试组: {index}/{total}")
        print(f"请将目标板设置到距离: {true_distance:.3f} m")
        print("")
        print("摆放要求：")
        print("1. 保持雷达固定不动。")
        print("2. 将目标板放在雷达正前方。")
        print("3. 目标板表面尽量垂直于雷达正前方方向。")
        print("4. 目标板中心高度应与雷达扫描平面一致。")
        print("5. 用卷尺或激光测距仪确认雷达中心到目标板表面的距离。")
        print("6. 近距离摆放时注意目标板不要碰到雷达外壳或安装结构。")
        print(
            "7. 清空目标角度窗口内的其他障碍物："
            f"{args.center_angle_deg:.3f} deg ± {half_window:.3f} deg。"
        )
        print("8. 摆放完成并等待目标板稳定后，再开始采集。")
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
    """收集单个距离点的 LaserScan 消息。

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


def extract_target_values(msg, true_distance, args):
    """从单帧 LaserScan 中提取目标板相关距离点。

    提取过程分两层：
    1. 角度 ROI：只保留正前方指定角度窗口内的有限距离点。
    2. 距离门限：在 ROI 内只保留接近当前真实距离的点。

    对盲区测试而言，距离门限不能过宽。默认 ±0.05 m 用于近距离目标，
    可以减少背景、支架、桌面边缘等非目标点混入统计。
    """

    center_rad = math.radians(args.center_angle_deg)
    half_window_rad = math.radians(args.angle_window_deg / 2.0)

    roi_values = []
    target_values = []

    for index, distance in enumerate(msg.ranges):
        # inf、nan、低于 range_min 或高于 range_max 的点都不参与统计。
        if not math.isfinite(distance):
            continue
        if distance < msg.range_min or distance > msg.range_max:
            continue

        angle_rad = msg.angle_min + msg.angle_increment * index
        if abs(circular_angle_diff(angle_rad, center_rad)) > half_window_rad:
            continue

        roi_values.append(distance)

        # distance_gate_m 为 0 时关闭距离筛选，只使用角度 ROI。
        if args.distance_gate_m <= 0.0:
            target_values.append(distance)
        elif abs(distance - true_distance) <= args.distance_gate_m:
            target_values.append(distance)

    return roi_values, target_values


def analyze_distance(messages, true_distance, args, test_index):
    """分析单个近距离点的检出稳定性和测距误差。

    每帧先提取目标点，再用近距离点集的中位数作为该帧测距值。随后统计
    有效帧率、平均误差、RMSE、P95/P99 绝对误差，并根据阈值判断该距离
    点是否可视为“稳定可检测”。
    """

    frame_rows = []
    measurements = []
    errors = []
    abs_errors = []
    roi_counts = []
    target_counts = []

    for frame_index, msg in enumerate(messages):
        roi_values, target_values = extract_target_values(msg, true_distance, args)
        roi_count = len(roi_values)
        target_count = len(target_values)

        roi_counts.append(roi_count)
        target_counts.append(target_count)

        measured_distance = None
        error = None
        abs_error = None
        status = "no_target_points"

        if target_values:
            # 使用与测距精度测试一致的近距离点集中位数代表单帧距离。
            measured_distance = estimate_frame_distance(target_values)
            error = measured_distance - true_distance
            abs_error = abs(error)
            measurements.append(measured_distance)
            errors.append(error)
            abs_errors.append(abs_error)
            status = "valid"

        frame_rows.append({
            "test_index": test_index,
            "true_distance_m": true_distance,
            "frame_index": frame_index,
            "stamp_s": stamp_to_sec(msg.header.stamp),
            "roi_valid_count": roi_count,
            "target_valid_count": target_count,
            "measured_distance_m": measured_distance,
            "error_m": error,
            "abs_error_m": abs_error,
            "status": status,
        })

    valid_frames = len(measurements)
    received_frames = len(messages)
    valid_frame_rate = (
        valid_frames / received_frames
        if received_frames > 0
        else 0.0
    )

    rmse = (
        math.sqrt(statistics.mean([value * value for value in errors]))
        if errors
        else None
    )

    pass_distance_point = is_distance_point_passed(
        valid_frames,
        valid_frame_rate,
        rmse,
        args,
    )

    notes = build_notes(
        received_frames,
        valid_frames,
        valid_frame_rate,
        rmse,
        args,
    )

    summary = {
        "test_index": test_index,
        "status": "valid" if valid_frames > 0 else "no_valid_frames",
        "pass_distance_point": pass_distance_point,
        "true_distance_m": true_distance,
        "requested_frames": args.frames,
        "received_frames": received_frames,
        "valid_frames": valid_frames,
        "valid_frame_rate": valid_frame_rate,
        "mean_distance_m": statistics.mean(measurements) if measurements else None,
        "mean_error_m": statistics.mean(errors) if errors else None,
        "std_error_m": statistics.stdev(errors) if len(errors) >= 2 else None,
        "rmse_m": rmse,
        "p95_abs_error_m": percentile(abs_errors, 95),
        "p99_abs_error_m": percentile(abs_errors, 99),
        "min_error_m": min(errors) if errors else None,
        "max_error_m": max(errors) if errors else None,
        "mean_roi_valid_count": statistics.mean(roi_counts) if roi_counts else None,
        "mean_target_valid_count": (
            statistics.mean(target_counts)
            if target_counts
            else None
        ),
        "notes": notes,
    }

    return summary, frame_rows


def is_distance_point_passed(valid_frames, valid_frame_rate, rmse, args):
    """判断单个距离点是否满足近距离稳定检出要求。

    当前判定包含两个核心条件：
    1. 有效帧率达到 min_valid_frame_rate。
    2. RMSE 不超过 max_rmse_m。

    当 max_rmse_m 设置为 0 时，表示只根据有效帧率判断，不使用 RMSE
    作为通过条件。
    """

    if valid_frames <= 0:
        return False

    if valid_frame_rate < args.min_valid_frame_rate:
        return False

    if args.max_rmse_m > 0.0:
        if rmse is None:
            return False
        if rmse > args.max_rmse_m:
            return False

    return True


def build_notes(received_frames, valid_frames, valid_frame_rate, rmse, args):
    """生成单个距离点的备注信息。

    备注会写入 distance_summary.csv 和 summary.md，用于快速解释某个
    距离点为什么没有通过，例如没有收到扫描、目标点不足、有效帧率
    低于阈值或 RMSE 超过阈值。
    """

    notes = []

    if received_frames == 0:
        notes.append("未收到扫描数据")
        return "；".join(notes)

    if received_frames < args.frames:
        notes.append("未在超时时间内采满计划帧数")

    if valid_frames == 0:
        notes.append("目标距离筛选窗口内没有有效点")
    elif valid_frame_rate < args.min_valid_frame_rate:
        notes.append("有效帧率低于阈值")

    if args.max_rmse_m > 0.0:
        if rmse is None:
            notes.append("RMSE 无法计算")
        elif rmse > args.max_rmse_m:
            notes.append("RMSE 超过阈值")

    return "；".join(notes)


def estimate_min_stable_distance(summaries, required_consecutive_passes):
    """根据连续通过规则估计最小稳定检测距离。

    从近到远检查每个距离点。如果从某个距离点开始，连续
    required_consecutive_passes 个距离点均通过，则该距离点被视为最小
    稳定检测距离。若找不到连续通过区间，则返回 None。
    """

    ordered = sorted(summaries, key=lambda row: row["true_distance_m"])

    for start_index in range(len(ordered)):
        end_index = start_index + required_consecutive_passes
        window = ordered[start_index:end_index]

        if len(window) < required_consecutive_passes:
            break

        if all(row["pass_distance_point"] for row in window):
            return ordered[start_index]["true_distance_m"], window

    return None, []


def print_distance_result(summary):
    """在终端打印单个距离点的快速测试结果。"""

    print("\n=== 当前近距离点测试结果 ===")
    print(f"true_distance_m: {summary['true_distance_m']:.3f}")
    print(f"status: {summary['status']}")
    print(f"pass_distance_point: {format_pass(summary['pass_distance_point'])}")
    print(f"received_frames: {summary['received_frames']}")
    print(f"valid_frames: {summary['valid_frames']}")
    print(f"valid_frame_rate: {summary['valid_frame_rate']:.3f}")

    if summary["valid_frames"] > 0:
        print(
            "mean_distance_m: "
            f"{format_optional(summary['mean_distance_m'])}"
        )
        print(f"mean_error_m: {format_optional(summary['mean_error_m'])}")
        print(f"std_error_m: {format_optional(summary['std_error_m'])}")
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


def print_final_result(estimated_distance, stable_window):
    """在终端打印最小稳定检测距离估计结果。"""

    print("\n=== 近距离盲区判定结果 ===")

    if estimated_distance is None:
        print("未找到满足连续通过条件的稳定检测距离。")
        return

    window_text = ", ".join(
        f"{row['true_distance_m']:.3f} m"
        for row in stable_window
    )
    print(f"估计最小稳定检测距离: {estimated_distance:.3f} m")
    print(f"连续通过距离点: {window_text}")


def write_distance_summary_csv(path, summaries):
    """写出每个距离点一行的汇总结果 CSV。"""

    fields = [
        "test_index",
        "status",
        "pass_distance_point",
        "true_distance_m",
        "requested_frames",
        "received_frames",
        "valid_frames",
        "valid_frame_rate",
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
        "notes",
    ]

    with path.open("w", newline="", encoding="utf-8") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=fields)
        writer.writeheader()
        for summary in summaries:
            row = {}
            for field in fields:
                if field == "pass_distance_point":
                    row[field] = format_pass(summary[field])
                else:
                    row[field] = format_optional(summary[field])
            writer.writerow(row)


def write_frame_metrics_csv(path, frame_rows):
    """写出逐帧统计 CSV，用于复查异常距离点。"""

    fields = [
        "test_index",
        "true_distance_m",
        "frame_index",
        "stamp_s",
        "roi_valid_count",
        "target_valid_count",
        "measured_distance_m",
        "error_m",
        "abs_error_m",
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


def write_summary_md(
    path,
    run_time,
    args,
    summaries,
    estimated_distance,
    stable_window,
    distance_csv,
    frame_csv,
):
    """生成面向人工阅读的 Markdown 近距离盲区测试摘要。"""

    with path.open("w", encoding="utf-8") as summary_file:
        summary_file.write("# 近距离盲区测试结果\n\n")

        summary_file.write("## 1. 测试场景\n\n")
        summary_file.write(
            "本次测试采用固定正前方平板目标场景。雷达保持固定，"
            "目标板按距离序列由近到远依次摆放。测试程序在每个距离点"
            "采集固定数量的 LaserScan 帧，并统计目标是否能够稳定检出。\n\n"
        )

        summary_file.write("## 2. 基本配置\n\n")
        summary_file.write(f"- 测试时间: {run_time}\n")
        summary_file.write(f"- 扫描话题: `{args.scan_topic}`\n")
        summary_file.write(
            "- 测试距离序列: "
            + ", ".join(f"{value:.3f} m" for value in args.distances)
            + "\n"
        )
        summary_file.write(f"- 每组计划采集帧数: {args.frames}\n")
        summary_file.write(f"- 每组最长等待时间: {args.timeout:.3f} s\n")
        summary_file.write(f"- 中心角: {args.center_angle_deg:.3f} deg\n")
        summary_file.write(
            f"- 角度窗口总宽度: {args.angle_window_deg:.3f} deg\n"
        )
        summary_file.write(
            f"- 目标距离筛选窗口: 真实距离 ± {args.distance_gate_m:.3f} m\n"
        )
        summary_file.write(
            f"- 有效帧率阈值: {args.min_valid_frame_rate:.3f}\n"
        )
        if args.max_rmse_m > 0.0:
            summary_file.write(f"- RMSE 阈值: {args.max_rmse_m:.3f} m\n")
        else:
            summary_file.write("- RMSE 阈值: 已关闭\n")
        summary_file.write(
            "- 连续通过距离点数量: "
            f"{args.required_consecutive_passes}\n"
        )

        summary_file.write("\n## 3. 盲区判定结论\n\n")
        if estimated_distance is None:
            summary_file.write(
                "未找到满足连续通过条件的稳定检测距离。建议增加更远距离点，"
                "或检查目标板对准、雷达最小量程和距离筛选窗口设置。\n"
            )
        else:
            stable_text = ", ".join(
                f"{row['true_distance_m']:.3f} m"
                for row in stable_window
            )
            summary_file.write(
                f"估计最小稳定检测距离为 **{estimated_distance:.3f} m**。\n\n"
            )
            summary_file.write(f"连续通过距离点: {stable_text}\n")

        summary_file.write("\n## 4. 距离点统计\n\n")
        summary_file.write(
            "| 序号 | 真实距离 m | 通过 | 接收帧数 | 有效帧数 | "
            "有效帧率 | 平均距离 m | 平均误差 m | RMSE m | "
            "P95绝对误差 m | P99绝对误差 m | 备注 |\n"
        )
        summary_file.write(
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
        )

        for summary in summaries:
            summary_file.write(
                f"| {summary['test_index']} "
                f"| {summary['true_distance_m']:.3f} "
                f"| {format_pass(summary['pass_distance_point'])} "
                f"| {summary['received_frames']} "
                f"| {summary['valid_frames']} "
                f"| {summary['valid_frame_rate']:.3f} "
                f"| {format_optional(summary['mean_distance_m'])} "
                f"| {format_optional(summary['mean_error_m'])} "
                f"| {format_optional(summary['rmse_m'])} "
                f"| {format_optional(summary['p95_abs_error_m'])} "
                f"| {format_optional(summary['p99_abs_error_m'])} "
                f"| {summary['notes']} |\n"
            )

        summary_file.write("\n## 5. 输出文件\n\n")
        summary_file.write(f"- 距离点统计: `{distance_csv.name}`\n")
        summary_file.write(f"- 逐帧统计: `{frame_csv.name}`\n")


def main():
    """脚本主入口。

    主流程包括：解析参数、创建结果目录、初始化 ROS 2 节点、按距离点
    采样、统计单点结果、估计最小稳定检测距离、写出 CSV 和 Markdown。
    """

    args = parse_args()
    run_time = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    label = safe_label(args.test_label)
    result_dir_name = f"{run_time}_{label}" if label else run_time
    result_dir = Path(args.output_dir) / result_dir_name
    result_dir.mkdir(parents=True, exist_ok=True)

    summary_md = result_dir / "summary.md"
    distance_csv = result_dir / "distance_summary.csv"
    frame_csv = result_dir / "frame_metrics.csv"

    print_overall_scene(args)
    print(f"\n结果将保存到: {result_dir}")

    rclpy.init()
    node = NearBlindZoneSampler(args.scan_topic)

    summaries = []
    all_frame_rows = []

    try:
        total = len(args.distances)
        for test_index, true_distance in enumerate(args.distances, start=1):
            action = prompt_for_distance(test_index, total, true_distance, args)

            if action == "quit":
                print("收到退出指令，结束后续近距离测试。")
                break

            if args.settle_seconds > 0.0:
                print(f"等待目标稳定: {args.settle_seconds:.1f} s")
                time.sleep(args.settle_seconds)

            print(
                f"开始采集第 {test_index} 组，"
                f"真实距离 {true_distance:.3f} m..."
            )
            messages = collect_messages(node, args.frames, args.timeout)
            summary, frame_rows = analyze_distance(
                messages,
                true_distance,
                args,
                test_index,
            )
            summaries.append(summary)
            all_frame_rows.extend(frame_rows)
            print_distance_result(summary)

    except (KeyboardInterrupt, ExternalShutdownException):
        print("\n收到 Ctrl+C，停止采集并保存已有结果。")

    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()

    estimated_distance, stable_window = estimate_min_stable_distance(
        summaries,
        args.required_consecutive_passes,
    )

    write_distance_summary_csv(distance_csv, summaries)
    write_frame_metrics_csv(frame_csv, all_frame_rows)
    write_summary_md(
        summary_md,
        run_time,
        args,
        summaries,
        estimated_distance,
        stable_window,
        distance_csv,
        frame_csv,
    )

    print_final_result(estimated_distance, stable_window)
    print("\n=== 测试结束 ===")
    print(f"summary_md: {summary_md}")
    print(f"distance_summary_csv: {distance_csv}")
    print(f"frame_metrics_csv: {frame_csv}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
