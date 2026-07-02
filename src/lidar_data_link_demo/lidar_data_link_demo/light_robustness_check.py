#!/usr/bin/env python3

import argparse     # 解析命令行参数，例如 --lux-values、--scan-topic 等。
import csv          # 写出 CSV 结果文件，便于表格软件和后续脚本分析。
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


# 本脚本只从 LaserScan 话题层面采集和分析，不区分数据来自哪类平台。
# 照度值必须由测试人员根据照度计读数通过 --lux-values 显式输入，
# 避免把示例值误写成真实实验数据。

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

    某些照度条件下可能完全没有有效目标帧，此时 mean、RMSE、P95 等
    统计量没有数学意义，会用 None 表示。写文件时将 None 写成空字符串，
    可以避免报告中出现 Python 内部表示。
    """

    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def markdown_cell(value):
    """把任意值整理成适合放进 Markdown 表格单元格的文本。

    用户输入的光照标签可能包含竖线或换行。直接写入 Markdown 表格会
    破坏列结构，因此这里做轻量转义。
    """

    text = format_optional(value)
    return (
        text.replace("\\", "\\\\")
        .replace("|", "\\|")
        .replace("\n", " ")
        .replace("\r", " ")
    )


def ensure_finite(name, value):
    """检查浮点参数必须是有限数值。

    argparse 的 type=float 会接受 nan 和 inf。如果这些值进入统计逻辑，
    会造成超时判断、异常阈值或照度记录失真，因此在参数校验阶段统一
    拒绝。
    """

    if not math.isfinite(value):
        raise ValueError(f"{name} 必须是有限数值，不能是 nan 或 inf。")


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

    百分位数用于描述误差尾部表现。相比最大误差，P95/P99 不会完全被
    单个偶发异常点支配，因此更适合写入正式测试报告。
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


def default_label_for_lux(lux_value, index):
    """根据照度值生成默认光照标签。

    当用户只提供 --lux-values 而不提供 --light-labels 时，脚本会用该
    函数生成稳定的标签，既方便阅读，也方便结果文件后续自动处理。
    """

    if float(lux_value).is_integer():
        lux_text = str(int(lux_value))
    else:
        lux_text = f"{lux_value:.1f}".replace(".", "p")
    return f"lux_{index}_{lux_text}"


def validate_args(args):
    """检查和整理命令行参数。

    光照鲁棒性测试至少需要一个照度点。若用户同时提供照度标签，标签
    数量必须与照度值数量一致。帧数、超时时间、目标距离、角度窗口、
    距离筛选窗口和异常误差阈值也必须位于合理范围。
    """

    if not args.lux_values:
        raise ValueError("必须通过 --lux-values 输入至少 1 个照度计读数。")

    for value in args.lux_values:
        ensure_finite("--lux-values", value)
        if value < 0.0:
            raise ValueError("照度值不能小于 0。")

    if args.light_labels is None:
        args.light_labels = [
            default_label_for_lux(value, index)
            for index, value in enumerate(args.lux_values, start=1)
        ]
    elif len(args.light_labels) != len(args.lux_values):
        raise ValueError("--light-labels 数量必须与 --lux-values 数量一致。")

    if args.frames <= 0:
        raise ValueError("--frames 必须大于 0。")

    ensure_finite("--timeout", args.timeout)
    if args.timeout <= 0.0:
        raise ValueError("--timeout 必须大于 0。")

    ensure_finite("--target-distance-m", args.target_distance_m)
    if args.target_distance_m <= 0.0:
        raise ValueError("--target-distance-m 必须大于 0。")

    ensure_finite("--center-angle-deg", args.center_angle_deg)

    ensure_finite("--angle-window-deg", args.angle_window_deg)
    if args.angle_window_deg <= 0.0:
        raise ValueError("--angle-window-deg 必须大于 0。")

    ensure_finite("--distance-gate-m", args.distance_gate_m)
    if args.distance_gate_m < 0.0:
        raise ValueError("--distance-gate-m 不能小于 0。")

    ensure_finite("--outlier-error-m", args.outlier_error_m)
    if args.outlier_error_m < 0.0:
        raise ValueError("--outlier-error-m 不能小于 0。")

    ensure_finite("--settle-seconds", args.settle_seconds)
    if args.settle_seconds < 0.0:
        raise ValueError("--settle-seconds 不能小于 0。")


class LightRobustnessSampler(Node):
    """光照鲁棒性测试采样节点。

    节点只负责订阅 LaserScan 并在采样窗口内缓存消息。测试人员调整光照
    条件时，collecting 为 False，收到的消息不会被保存；开始某个照度点
    采集后，collecting 设置为 True，回调才会把 LaserScan 放入缓存。
    """

    def __init__(self, scan_topic):
        """创建 LaserScan 订阅器。

        参数:
            scan_topic: 要订阅的扫描话题，例如 /scan 或 /real_scan。
        """

        super().__init__("light_robustness_checker")
        self.scan_messages = []
        self.collecting = False

        self.create_subscription(
            LaserScan,
            scan_topic,
            self.on_scan,
            qos_profile_sensor_data,
        )

    def reset(self):
        """清空当前照度点的消息缓存。

        每个照度点应独立统计。开始采集新照度点前，必须清掉上一组消息，
        避免旧数据混入当前光照条件的统计结果。
        """

        self.scan_messages = []

    def on_scan(self, msg):
        """LaserScan 订阅回调。

        rclpy.spin_once() 处理到扫描消息时会触发本函数。只有 collecting
        为 True 时才保存消息，这样可以精确控制每个照度点的采样区间。
        """

        if self.collecting:
            self.scan_messages.append(msg)


def parse_args():
    """解析光照鲁棒性测试的命令行参数。

    本脚本从 LaserScan 话题层面采集数据。默认采用三个照度点，用户应
    根据照度计读数通过 --lux-values 输入实际值。
    """

    parser = argparse.ArgumentParser(
        description="固定目标光照鲁棒性测试",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例:\n"
            "  python3 light_robustness_check.py --scan-topic /scan "
            "--lux-values 50 300 1000\n"
            "  python3 light_robustness_check.py --scan-topic /real_scan "
            "--lux-values 80 350 1200 --light-labels dark normal bright\n"
        ),
    )
    parser.add_argument(
        "--scan-topic",
        default="/scan",
        help="LaserScan 话题名，默认 /scan",
    )
    parser.add_argument(
        "--lux-values",
        type=float,
        nargs="+",
        required=True,
        metavar="LUX",
        help="照度计实测读数序列，单位 lux，必填，例如 50 300 1000",
    )
    parser.add_argument(
        "--light-labels",
        nargs="+",
        default=None,
        metavar="LABEL",
        help="光照条件标签；数量必须与 --lux-values 一致",
    )
    parser.add_argument(
        "--target-distance-m",
        type=float,
        default=1.0,
        help="目标板到雷达中心的真实距离，单位 m，默认 1.0",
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
        default=0.30,
        help="目标距离筛选半宽，默认目标距离 ±0.30 m",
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
        help="每个照度点计划采集的 LaserScan 帧数，默认 100",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=25.0,
        help="每个照度点最长采样等待时间，单位 s，默认 25",
    )
    parser.add_argument(
        "--settle-seconds",
        type=float,
        default=1.0,
        help="调整光照后等待稳定的时间，单位 s，默认 1",
    )
    parser.add_argument(
        "--output-dir",
        default="results/light_robustness",
        help="结果输出根目录，默认 results/light_robustness",
    )
    parser.add_argument(
        "--test-label",
        default="light_robustness",
        help="结果目录标签，默认 light_robustness",
    )
    parser.add_argument(
        "--auto-confirm",
        action="store_true",
        help="自动确认每个照度点，适合非交互环境或脚本化测试",
    )

    args = parser.parse_args()
    try:
        validate_args(args)
    except ValueError as error:
        parser.error(str(error))
    return args


def print_overall_scene(args):
    """打印本次光照鲁棒性测试的总体配置。"""

    half_window = args.angle_window_deg / 2.0
    light_text = ", ".join(
        f"{label}={lux:.3f} lux"
        for label, lux in zip(args.light_labels, args.lux_values)
    )

    print("\n=== 固定目标光照鲁棒性测试 ===")
    print("固定测试场景：目标距离和目标方向保持不变，只改变光照条件。")
    print("本脚本只从 LaserScan 话题采集数据，并按照度计读数分组统计。")
    print(f"扫描话题: {args.scan_topic}")
    print(f"照度条件: {light_text}")
    print(f"目标距离: {args.target_distance_m:.3f} m")
    print(
        f"目标角度窗口: {args.center_angle_deg:.3f} deg "
        f"± {half_window:.3f} deg"
    )
    print(f"目标距离筛选: 目标距离 ± {args.distance_gate_m:.3f} m")
    if args.outlier_error_m > 0.0:
        print(f"异常帧误差阈值: {args.outlier_error_m:.3f} m")
    else:
        print("异常帧误差阈值: 已关闭")
    print(f"每组计划采集帧数: {args.frames}")
    print(f"每组最长等待时间: {args.timeout:.3f} s")


def prompt_for_light_condition(index, total, light_label, lux_value, args):
    """提示测试人员设置当前光照条件，并等待确认。

    脚本无法自动知道照度是否已经调好，因此每个照度点采样前都暂停，
    要求测试人员按照度计读数完成场景设置后再按 Enter。
    """

    if args.auto_confirm:
        return "start"

    half_window = args.angle_window_deg / 2.0

    while True:
        print("\n=== 光照条件设置提示 ===")
        print(f"当前测试组: {index}/{total}")
        print(f"光照标签: {light_label}")
        print(f"目标照度计读数: {lux_value:.3f} lux")
        print("")
        print("摆放和采集要求：")
        print("1. 保持雷达位置不变。")
        print("2. 保持目标板距离和方向不变。")
        print(f"3. 目标板距离保持为: {args.target_distance_m:.3f} m。")
        print(f"4. 目标板中心方向保持为: {args.center_angle_deg:.3f} deg。")
        print("5. 使用照度计确认当前光照条件已经达到本组照度读数。")
        print(
            "6. 清空目标角度窗口内的其他障碍物："
            f"{args.center_angle_deg:.3f} deg ± {half_window:.3f} deg。"
        )
        print("7. 光照和目标均稳定后，再开始采集。")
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
    """收集单个照度点的 LaserScan 消息。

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


def extract_target_values(msg, args):
    """从单帧 LaserScan 中提取目标板相关距离点。

    提取过程分两层：
    1. 角度 ROI：只保留目标方向附近的小角度窗口内的有限距离点。
    2. 距离门限：在 ROI 内只保留接近目标真实距离的点。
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
        elif abs(distance - args.target_distance_m) <= args.distance_gate_m:
            target_values.append(distance)

    return roi_values, target_values


def is_error_outlier(abs_error, args):
    """判断一个有效帧是否属于误差异常帧。

    outlier_error_m 为 0 时关闭误差异常判定。无目标帧不在这里统计，
    而是在分析函数中单独计入 no_target_frames 和 abnormal_frames。
    """

    if args.outlier_error_m <= 0.0:
        return False
    return abs_error > args.outlier_error_m


def analyze_light_condition(messages, light_label, lux_value, args, test_index):
    """分析单个照度条件下的测距稳定性和异常帧比例。

    每帧先提取目标点，再用近距离点集的中位数作为该帧测距值。随后统计
    有效帧率、无目标帧比例、异常帧比例、平均误差、RMSE、P95/P99 等。
    """

    frame_rows = []
    measurements = []
    errors = []
    abs_errors = []
    roi_counts = []
    target_counts = []
    no_target_frames = 0
    no_roi_frames = 0
    gate_rejected_frames = 0
    error_outlier_frames = 0

    for frame_index, msg in enumerate(messages):
        roi_values, target_values = extract_target_values(msg, args)
        roi_count = len(roi_values)
        target_count = len(target_values)

        roi_counts.append(roi_count)
        target_counts.append(target_count)

        measured_distance = None
        error = None
        abs_error = None
        is_error_outlier_frame = False
        is_abnormal_frame = False
        status = "no_target_points"

        if target_values:
            measured_distance = estimate_frame_distance(target_values)
            error = measured_distance - args.target_distance_m
            abs_error = abs(error)
            is_error_outlier_frame = is_error_outlier(abs_error, args)
            is_abnormal_frame = is_error_outlier_frame

            measurements.append(measured_distance)
            errors.append(error)
            abs_errors.append(abs_error)
            status = "error_outlier" if is_error_outlier_frame else "valid"
        else:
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

        frame_rows.append({
            "test_index": test_index,
            "light_label": light_label,
            "lux": lux_value,
            "frame_index": frame_index,
            "stamp_s": stamp_to_sec(msg.header.stamp),
            "roi_valid_count": roi_count,
            "target_valid_count": target_count,
            "measured_distance_m": measured_distance,
            "error_m": error,
            "abs_error_m": abs_error,
            "is_error_outlier": is_error_outlier_frame,
            "is_abnormal": is_abnormal_frame,
            "status": status,
        })

    valid_frames = len(measurements)
    received_frames = len(messages)
    valid_frame_rate = (
        valid_frames / received_frames
        if received_frames > 0
        else 0.0
    )
    no_target_frame_rate = (
        no_target_frames / received_frames
        if received_frames > 0
        else 0.0
    )
    error_outlier_frame_rate = (
        error_outlier_frames / received_frames
        if received_frames > 0
        else 0.0
    )
    abnormal_frames = no_target_frames + error_outlier_frames
    abnormal_frame_rate = (
        abnormal_frames / received_frames
        if received_frames > 0
        else 0.0
    )

    rmse = (
        math.sqrt(statistics.mean([value * value for value in errors]))
        if errors
        else None
    )

    summary = {
        "test_index": test_index,
        "light_label": light_label,
        "lux": lux_value,
        "status": "valid" if valid_frames > 0 else "no_valid_frames",
        "target_distance_m": args.target_distance_m,
        "center_angle_deg": args.center_angle_deg,
        "requested_frames": args.frames,
        "received_frames": received_frames,
        "valid_frames": valid_frames,
        "no_target_frames": no_target_frames,
        "no_roi_frames": no_roi_frames,
        "gate_rejected_frames": gate_rejected_frames,
        "error_outlier_frames": error_outlier_frames,
        "abnormal_frames": abnormal_frames,
        "valid_frame_rate": valid_frame_rate,
        "no_target_frame_rate": no_target_frame_rate,
        "error_outlier_frame_rate": error_outlier_frame_rate,
        "abnormal_frame_rate": abnormal_frame_rate,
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
        "notes": build_notes(
            received_frames,
            valid_frames,
            no_target_frames,
            no_roi_frames,
            gate_rejected_frames,
            error_outlier_frames,
            args,
        ),
    }

    return summary, frame_rows


def build_notes(
    received_frames,
    valid_frames,
    no_target_frames,
    no_roi_frames,
    gate_rejected_frames,
    error_outlier_frames,
    args,
):
    """生成单个照度条件的备注信息。

    备注会写入 light_summary.csv 和 summary.md，用于快速解释某个照度点
    为什么没有有效结果或为什么异常帧较多。
    """

    notes = []

    if received_frames == 0:
        notes.append("未收到扫描数据")
        return "；".join(notes)

    if received_frames < args.frames:
        notes.append("未在超时时间内采满计划帧数")

    if valid_frames == 0:
        if no_roi_frames == received_frames:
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


def print_light_result(summary):
    """在终端打印单个照度条件的快速测试结果。"""

    print("\n=== 当前光照条件测试结果 ===")
    print(f"light_label: {summary['light_label']}")
    print(f"lux: {summary['lux']:.3f}")
    print(f"status: {summary['status']}")
    print(f"received_frames: {summary['received_frames']}")
    print(f"valid_frames: {summary['valid_frames']}")
    print(f"valid_frame_rate: {summary['valid_frame_rate']:.3f}")
    print(f"no_target_frame_rate: {summary['no_target_frame_rate']:.3f}")
    print(
        "error_outlier_frame_rate: "
        f"{summary['error_outlier_frame_rate']:.3f}"
    )
    print(f"abnormal_frame_rate: {summary['abnormal_frame_rate']:.3f}")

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


def write_light_summary_csv(path, summaries):
    """写出每个照度条件一行的汇总结果 CSV。"""

    fields = [
        "test_index",
        "light_label",
        "lux",
        "status",
        "target_distance_m",
        "center_angle_deg",
        "requested_frames",
        "received_frames",
        "valid_frames",
        "no_target_frames",
        "no_roi_frames",
        "gate_rejected_frames",
        "error_outlier_frames",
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
        "notes",
        "run_time",
        "scan_topic",
        "angle_window_deg",
        "distance_gate_m",
        "outlier_error_m",
        "timeout_s",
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
    """写出逐帧统计 CSV，用于复查异常照度条件。"""

    fields = [
        "test_index",
        "light_label",
        "lux",
        "frame_index",
        "stamp_s",
        "roi_valid_count",
        "target_valid_count",
        "measured_distance_m",
        "error_m",
        "abs_error_m",
        "is_error_outlier",
        "is_abnormal",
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


def summarize_run_status(summaries):
    """生成 Markdown 报告开头使用的测试状态说明。

    当前脚本不内置 PASS/FAIL 阈值，主要输出不同照度下的统计指标。
    但报告仍需要说明本次数据是否足够用于后续判断。
    """

    if not summaries:
        return "NO_DATA", "未采集任何照度条件，无法形成光照鲁棒性指标。"

    if all(summary["received_frames"] == 0 for summary in summaries):
        return (
            "DATA_INSUFFICIENT",
            "所有照度条件均未收到扫描数据，请检查扫描话题和雷达数据发布状态。",
        )

    if all(summary["valid_frames"] == 0 for summary in summaries):
        return (
            "DATA_INSUFFICIENT",
            "所有照度条件均未提取到目标点，请检查目标方向、目标距离和筛选窗口。",
        )

    if any(summary["valid_frames"] == 0 for summary in summaries):
        return (
            "METRICS_ONLY_WITH_WARNINGS",
            "已生成统计指标，但部分照度条件没有有效目标帧；本脚本不内置 PASS/FAIL 判定。",
        )

    return (
        "METRICS_ONLY",
        "已生成统计指标；本脚本不内置 PASS/FAIL 判定，应结合产品阈值进行解释。",
    )


def write_summary_md(path, run_time, args, summaries, light_csv, frame_csv):
    """生成面向人工阅读的 Markdown 光照鲁棒性测试摘要。"""

    run_status, run_status_note = summarize_run_status(summaries)

    with path.open("w", encoding="utf-8") as summary_file:
        summary_file.write("# 光照鲁棒性测试结果\n\n")

        summary_file.write("## 0. 测试状态\n\n")
        summary_file.write(f"- 测试状态: **{run_status}**\n")
        summary_file.write(f"- 状态说明: {run_status_note}\n")
        summary_file.write(
            "- 判定说明: 当前脚本仅输出光照鲁棒性统计指标，不自动给出通过或失败结论。\n"
        )
        summary_file.write("\n")

        summary_file.write("## 1. 测试场景\n\n")
        summary_file.write(
            "本次测试固定目标距离和目标方向，仅改变光照条件。测试人员使用"
            "照度计记录每组光照条件的照度值，程序从指定 LaserScan 话题采集"
            "扫描帧，并统计不同照度下的目标有效帧率、测距误差和异常帧比例。\n"
        )

        summary_file.write("\n## 2. 基本配置\n\n")
        summary_file.write(f"- 测试时间: {run_time}\n")
        summary_file.write(f"- 扫描话题: `{args.scan_topic}`\n")
        summary_file.write(f"- 目标距离: {args.target_distance_m:.3f} m\n")
        summary_file.write(f"- 中心角: {args.center_angle_deg:.3f} deg\n")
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
        summary_file.write(
            "- 照度条件: "
            + ", ".join(
                f"{label}={lux:.3f} lux"
                for label, lux in zip(args.light_labels, args.lux_values)
            )
            + "\n"
        )

        summary_file.write("\n## 3. 光照条件统计\n\n")
        summary_file.write(
            "| 序号 | 标签 | 照度 lux | 状态 | 接收帧数 | 有效帧数 | "
            "有效帧率 | 无目标帧率 | 误差异常帧率 | 总异常帧率 | "
            "平均误差 m | RMSE m | P95绝对误差 m | P99绝对误差 m | 备注 |\n"
        )
        summary_file.write(
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
        )

        for summary in summaries:
            summary_file.write(
                f"| {summary['test_index']} "
                f"| {markdown_cell(summary['light_label'])} "
                f"| {summary['lux']:.3f} "
                f"| {summary['status']} "
                f"| {summary['received_frames']} "
                f"| {summary['valid_frames']} "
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
            "应重点比较不同照度条件下的有效帧率、RMSE、P95/P99 绝对误差和"
            "总异常帧率。总异常帧包括无目标帧和误差异常帧；误差异常帧只统计"
            "已经识别到目标但绝对误差超过阈值的帧。如果照度变化后有效帧率"
            "明显下降、总异常帧率升高或误差分布显著变宽，应进一步复查目标"
            "摆放、照度读数、距离筛选窗口和目标表面反射特性。\n"
        )

        summary_file.write("\n## 5. 输出文件\n\n")
        summary_file.write(f"- 光照条件统计: `{light_csv}`\n")
        summary_file.write(f"- 逐帧统计: `{frame_csv}`\n")


def main():
    """脚本主入口。

    主流程包括：解析参数、创建结果目录、初始化 ROS 2 节点、按照度点
    采样、统计单个光照条件结果、写出 CSV 和 Markdown。
    """

    args = parse_args()
    run_time = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    label = safe_label(args.test_label)
    result_dir_name = f"{run_time}_{label}" if label else run_time
    result_dir = Path(args.output_dir) / result_dir_name
    result_dir.mkdir(parents=True, exist_ok=True)

    summary_md = result_dir / "summary.md"
    light_csv = result_dir / "light_summary.csv"
    frame_csv = result_dir / "frame_metrics.csv"

    print_overall_scene(args)
    print(f"\n结果将保存到: {result_dir}")

    rclpy.init()
    node = LightRobustnessSampler(args.scan_topic)

    summaries = []
    all_frame_rows = []

    try:
        total = len(args.lux_values)
        for test_index, (light_label, lux_value) in enumerate(
            zip(args.light_labels, args.lux_values),
            start=1,
        ):
            action = prompt_for_light_condition(
                test_index,
                total,
                light_label,
                lux_value,
                args,
            )

            if action == "quit":
                print("收到退出指令，结束后续光照测试。")
                break

            if args.settle_seconds > 0.0:
                print(f"等待光照和目标稳定: {args.settle_seconds:.1f} s")
                time.sleep(args.settle_seconds)

            print(
                f"开始采集第 {test_index} 组，"
                f"{light_label}={lux_value:.3f} lux..."
            )
            messages = collect_messages(node, args.frames, args.timeout)
            summary, frame_rows = analyze_light_condition(
                messages,
                light_label,
                lux_value,
                args,
                test_index,
            )
            summary.update({
                "run_time": run_time,
                "scan_topic": args.scan_topic,
                "angle_window_deg": args.angle_window_deg,
                "distance_gate_m": args.distance_gate_m,
                "outlier_error_m": args.outlier_error_m,
                "timeout_s": args.timeout,
            })
            summaries.append(summary)
            all_frame_rows.extend(frame_rows)
            print_light_result(summary)

    except (KeyboardInterrupt, ExternalShutdownException):
        print("\n收到 Ctrl+C，停止采集并保存已有结果。")

    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()

    write_light_summary_csv(light_csv, summaries)
    write_frame_metrics_csv(frame_csv, all_frame_rows)
    write_summary_md(summary_md, run_time, args, summaries, light_csv, frame_csv)

    run_status, run_status_note = summarize_run_status(summaries)

    print("\n=== 测试结束 ===")
    print(f"run_status: {run_status}")
    print(f"run_status_note: {run_status_note}")
    print(f"summary_md: {summary_md}")
    print(f"light_summary_csv: {light_csv}")
    print(f"frame_metrics_csv: {frame_csv}")

    if run_status in ("NO_DATA", "DATA_INSUFFICIENT"):
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
