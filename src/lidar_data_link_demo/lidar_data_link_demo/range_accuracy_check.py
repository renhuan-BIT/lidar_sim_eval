
import argparse     # 解析命令行参数
import csv
import math
import statistics   # 统计计算
import sys
import time         # 单调时钟
from datetime import datetime       # 生成结果目录时间戳
from pathlib import Path            # 跨平台路径拼接

import rclpy
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data       # 低延迟数据传输策略
from sensor_msgs.msg import LaserScan               # 2D雷达标准消息类型


# 默认给出三组正前方平板目标距离测试，也支持通过
# --distances D [D ...] 输入任意数量的测试距离点。
DEFAULT_DISTANCES = [0.5, 1.0, 1.5]

# 单帧测距时不直接使用全部目标点中位数，也不直接使用最小值。
# 对正前方平板目标而言，如果中心角存在轻微对准误差，ROI 内较近的点
# 通常更接近目标板法线方向；但单个最小值又容易被异常短点支配。
# 因此这里默认取“最小 10% 目标点，且至少 3 个点”的中位数。
NEAR_DISTANCE_RATIO = 0.10
NEAR_DISTANCE_MIN_COUNT = 3


def stamp_to_sec(stamp):
    return stamp.sec + stamp.nanosec * 1e-9

def format_optional(value, digits=6):
    """
        把可能为空的统计值格式化成适合写 CSV/Markdown 的字符串。
    """

    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)

# 计算P95和P99
def percentile(values, percent):
    """
    计算线性插值百分位数，用于统计 P95/P99 绝对误差。
    """

    if not values:
        return None

    sorted_values = sorted(values)
    if len(sorted_values) == 1:
        return sorted_values[0]

    # 使用 [0, len - 1] 区间上的线性插值位置。
    rank = (percent / 100.0) * (len(sorted_values) - 1)
    low_index = int(math.floor(rank))
    high_index = int(math.ceil(rank))

    if low_index == high_index:
        return sorted_values[low_index]

    # rank 落在两个样本之间时，按距离做线性插值。
    weight = rank - low_index
    return (
        sorted_values[low_index] * (1.0 - weight)
        + sorted_values[high_index] * weight
    )

# 计算两个角度的差，规范到 [-pi, pi]
def circular_angle_diff(angle_rad, center_rad):
    return math.atan2(
        math.sin(angle_rad - center_rad),
        math.cos(angle_rad - center_rad),
    )

def safe_label(label):
    """
        把用户输入的测试标签整理成适合放入目录名的字符串。
    """

    cleaned = []
    for char in label:
        if char.isalnum() or char in ("-", "_"):
            cleaned.append(char)
        else:
            cleaned.append("_")
    return "".join(cleaned).strip("_")


def estimate_frame_distance(target_values):
    """估计单帧目标板距离。

    当前测试场景是正前方平板目标。若目标板或中心角存在轻微对准误差，
    ROI 内距离较小的目标点通常更接近目标板的法线方向，因此比全体点
    中位数更接近雷达到平面的最短距离。但直接取 min 会被单个异常短点
    明显影响，所以采用“近距离点集的中位数”作为折中：

    1. 将目标点距离从小到大排序。
    2. 选取最小 10% 的点；若点数足够，至少取 3 个点。
    3. 对该近距离点集取中位数，作为本帧测距值。

    参数:
        target_values: ROI 内且满足距离门限的目标点距离列表。

    返回:
        float | None: 单帧测距估计；target_values 为空时返回 None。
    """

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

# 节点类
class RangeAccuracySampler(Node):

    def __init__(self, scan_topic):

        # scan_topic: 要订阅的 LaserScan 话题，例如 /real_scan 或 /scan
        super().__init__("range_accuracy_checker")
        self.scan_messages = []

        # collecting 是采样开关。脚本等待人工摆放目标板时不保存消息，
        # 只有进入某个距离点采集阶段才把消息写入 scan_messages。
        self.collecting = False

        self.create_subscription(           # 创建订阅器
            LaserScan,                      # 订阅的消息类型
            scan_topic,                     # 话题名字
            self.on_scan,                   # 订阅回调
            qos_profile_sensor_data,        # 订阅话题时使用传感器数据 QoS 策略
        )

    def reset(self):
        self.scan_messages = []

    def on_scan(self, msg):
        if self.collecting:
            self.scan_messages.append(msg)

def parse_args():
    """解析命令行参数。

    参数设计原则：
    1. 默认订阅外部已发布的 LaserScan 话题 /scan。
    2. 默认给出三组距离，也允许按现场需要输入更多或更少距离点。
    3. ROI 中心角和窗口可调，便于不同雷达角度定义下微调。
    4. distance_gate_m 用于排除背景和非目标物体。

    返回:
        argparse.Namespace: 所有脚本参数。
    """

    parser = argparse.ArgumentParser(
        description="正前方平板目标多距离点测距精度测试"
    )
    parser.add_argument("--scan-topic", default="/scan")
    parser.add_argument(
        "--distances",
        type=float,
        nargs="+",
        default=DEFAULT_DISTANCES,
        metavar="D",
        help="一个或多个真实距离，单位 m，默认 0.5 1.0 1.5",
    )
    parser.add_argument("--frames", type=int, default=100)
    parser.add_argument("--timeout", type=float, default=25.0)
    parser.add_argument("--center-angle-deg", type=float, default=0.0)
    parser.add_argument(
        "--angle-window-deg",
        type=float,
        default=6.0,
        help="角度窗口总宽度，默认 6 度，即中心角左右各 3 度",
    )
    parser.add_argument(
        "--distance-gate-m",
        type=float,
        default=0.30,
        help="目标距离筛选窗口，默认只保留真实距离正负 0.30 m 内的点",
    )
    parser.add_argument("--settle-seconds", type=float, default=1.0)
    parser.add_argument(
        "--output-dir",
        default="results/range_accuracy",
    )
    parser.add_argument(
        "--test-label",
        default="front_board_distance",
    )
    parser.add_argument(
        "--auto-confirm",
        action="store_true",
        help="自动确认每个距离点，直接按 --distances 顺序采集",
    )
    args = parser.parse_args()
    validate_args(parser, args)
    return args

def validate_args(parser, args):
    """校验命令行参数中与距离点数量相关的基本约束。

    argparse 已经负责把 --distances 后面的文本转换成 float。本函数只
    检查这些数值在测距测试中是否物理成立：至少有一个距离点，且每个
    距离必须是有限正数。

    参数:
        parser: argparse.ArgumentParser 对象，用于输出标准错误信息。
        args: parse_args 解析后的参数对象。
    """

    if not args.distances:
        parser.error("--distances 至少需要输入 1 个真实距离。")

    for distance in args.distances:
        if not math.isfinite(distance):
            parser.error("--distances 中每个距离都必须是有限数值。")
        if distance <= 0.0:
            parser.error("--distances 中每个距离都必须大于 0。")

def print_overall_scene(args):
    half_window = args.angle_window_deg / 2.0
    distances_text = ", ".join(f"{value:.3f} m" for value in args.distances)

    print("\n=== 正前方平板目标测距精度测试 ===")
    print("固定测试场景：雷达固定不动，目标板位于雷达正前方。")
    print("本脚本会执行多个距离点测试，每组采集前需要人工摆放目标板。")
    print(f"扫描话题: {args.scan_topic}")
    print(f"测试距离点: {distances_text}")
    print(
        f"目标角度窗口: {args.center_angle_deg:.3f} deg "
        f"± {half_window:.3f} deg"
    )
    print(f"每组计划采集帧数: {args.frames}")
    print(f"每组最长等待时间: {args.timeout:.3f} s")
    print(f"目标距离筛选: 真实距离 ± {args.distance_gate_m:.3f} m")

def prompt_for_distance(index, total, true_distance, args):
    """提示测试人员摆放目标板，并等待确认。

    人工移动距离时，脚本无法知道目标板是否已经摆好、是否还在晃动、
    距离是否已经量准。因此每个距离点采集前都暂停，要求测试人员
    按提示完成场景设置后再按 Enter。

    参数:
        index: 当前距离点序号，从 1 开始。
        total: 距离点总数，由 --distances 决定。
        true_distance: 当前距离点真实距离，单位 m。
        args: 命令行参数。

    返回:
        str: start 表示开始采集，quit 表示结束测试。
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
        print(
            "6. 清空目标角度窗口内的其他障碍物："
            f"{args.center_angle_deg:.3f} deg ± {half_window:.3f} deg。"
        )
        print("7. 摆放完成并等待目标板稳定后，再开始采集。")
        print("")
        print("操作：直接按 Enter 开始采集；输入 r 重新显示提示；")
        print("      输入 q 结束测试。")

        try:
            choice = input("> ").strip().lower()
        except EOFError:
            # 在非交互环境中运行时，input 可能抛 EOFError。
            # 为了避免脚本直接崩溃，这里自动开始采集。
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
    """收集一个距离点的 LaserScan 帧。

    采集过程有两个停止条件：
    1. 收到 frames 指定的帧数。
    2. 达到 timeout 指定的最长等待时间。

    参数:
        node: RangeAccuracySampler 节点。
        frames: 计划采集帧数。
        timeout: 最长等待时间，单位 s。

    返回:
        list[LaserScan]: 本距离点采集到的扫描帧。
    """

    node.reset()
    node.collecting = True
    deadline = time.monotonic() + timeout

    while (
        rclpy.ok()
        and len(node.scan_messages) < frames
        and time.monotonic() < deadline
    ):
        # spin_once 会处理订阅回调，把收到的 LaserScan 放进 node.scan_messages。
        rclpy.spin_once(node, timeout_sec=0.1)

    node.collecting = False
    return list(node.scan_messages)

# 从目标中提取相关距离点
def extract_target_values(msg, true_distance, args):
    """从单帧 LaserScan 中提取目标板相关距离点。

    提取分两层：
    1. 角度 ROI：只取中心角附近的小角度窗口，例如正前方 ±3 度。
    2. 距离门限：在 ROI 内只保留接近真实距离的点，排除背景墙、
       地面边缘或其他障碍物。

    参数:
        msg: 单帧 LaserScan。
        true_distance: 当前距离点真实距离，单位 m。
        args: 命令行参数。

    返回:
        tuple[list[float], list[float]]:
            roi_values: ROI 角度窗口内所有有效点。
            target_values: ROI 内且满足真实距离门限的目标点。
    """

    center_rad = math.radians(args.center_angle_deg)
    half_window_rad = math.radians(args.angle_window_deg / 2.0)

    # roi_values 记录角度窗口内所有有效距离点，用于判断窗口内是否有数据。
    # target_values 在 ROI 基础上再加真实距离门限，用于排除背景墙或旁边障碍物。
    roi_values = []
    target_values = []

    for index, distance in enumerate(msg.ranges):
        # LaserScan 中 inf/nan 和量程外点不参与测距统计。
        if not math.isfinite(distance):
            continue
        if distance < msg.range_min or distance > msg.range_max:
            continue

        # 当前测试场景固定为正前方平板目标，所以只取中心角附近的小窗口。
        angle_rad = msg.angle_min + msg.angle_increment * index
        if abs(circular_angle_diff(angle_rad, center_rad)) > half_window_rad:
            continue

        roi_values.append(distance)

        # distance_gate_m <= 0 表示关闭距离门限，只用角度 ROI 选点。
        # 默认开启距离门限，以减少背景或非目标物体对结果的影响。
        if args.distance_gate_m <= 0.0:
            target_values.append(distance)
        elif abs(distance - true_distance) <= args.distance_gate_m:
            target_values.append(distance)

    return roi_values, target_values

# 单次测距误差统计分析
def analyze_distance(messages, true_distance, args, test_index):
    """分析单个真实距离点的逐帧误差和汇总统计。

    每一帧先提取目标点，再用近距离目标点集的中位数作为该帧测距值。
    该方法兼顾平板目标角度对准误差和单点异常值抑制。之后计算误差、
    绝对误差，并汇总平均误差、标准差、RMSE、P95/P99。

    参数:
        messages: 当前距离点采集到的 LaserScan 列表。
        true_distance: 当前距离点真实距离，单位 m。
        args: 命令行参数。
        test_index: 当前距离点序号。

    返回:
        tuple[dict, list[dict]]:
            summary: 当前距离点的一行汇总统计。
            frame_rows: 当前距离点逐帧统计数据。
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
            # 用近距离点集的中位数代表单帧测距值。这样既能缓解
            # 中心角轻微没对准导致的斜向距离偏大，又避免单个最小值
            # 被异常短点支配。
            measured_distance = estimate_frame_distance(target_values)
            error = measured_distance - true_distance
            abs_error = abs(error)
            measurements.append(measured_distance)
            errors.append(error)
            abs_errors.append(abs_error)
            status = "valid"

        # frame_rows 会写入 frame_metrics.csv，用于逐帧复查。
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

    # 每个距离点输出一行汇总结果，对应 distance_summary.csv。
    summary = {
        "test_index": test_index,
        "status": "valid" if valid_frames > 0 else "no_valid_frames",
        "true_distance_m": true_distance,
        "requested_frames": args.frames,
        "received_frames": received_frames,
        "valid_frames": valid_frames,
        "valid_frame_rate": valid_frame_rate,
        "mean_distance_m": statistics.mean(measurements) if measurements else None,
        "mean_error_m": statistics.mean(errors) if errors else None,
        "std_error_m": statistics.stdev(errors) if len(errors) >= 2 else None,
        "rmse_m": (
            math.sqrt(statistics.mean([value * value for value in errors]))
            if errors
            else None
        ),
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
        "notes": "",
    }

    # notes 给出常见异常原因，便于测试后快速定位问题。
    if received_frames < args.frames:
        summary["notes"] = "未在超时时间内采满计划帧数"
    if received_frames == 0:
        summary["notes"] = "未收到扫描数据"
    elif valid_frames == 0:
        summary["notes"] = "目标距离筛选窗口内没有有效点"

    return summary, frame_rows

def print_distance_result(summary):
    """在终端打印单个距离点的快速结果。

    这个输出用于现场判断当前距离点是否明显异常，例如没有有效帧、
    平均误差过大、P95/P99 明显偏大等。

    参数:
        summary: 单个距离点汇总统计。
    """

    print("\n=== 当前距离测试结果 ===")
    print(f"true_distance_m: {summary['true_distance_m']:.3f}")
    print(f"status: {summary['status']}")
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


def write_distance_summary_csv(path, summaries):
    """写每个距离点一行的汇总结果。

    distance_summary.csv 是本测试最重要的表格，适合直接放进报告或
    用表格软件查看不同距离点的误差随距离变化趋势。

    参数:
        path: 输出 CSV 路径。
        summaries: 所有距离点汇总统计。
    """

    fields = [
        "test_index",
        "status",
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
                row[field] = format_optional(summary[field])
            writer.writerow(row)


def write_frame_metrics_csv(path, frame_rows):
    """写逐帧结果，方便复查异常帧或二次分析。

    frame_metrics.csv 比 distance_summary.csv 更细，每一帧一行。
    如果某个距离点汇总结果异常，可回到这个文件查看是所有帧都偏，
    还是只有少数帧出现异常。

    参数:
        path: 输出 CSV 路径。
        frame_rows: 所有距离点的逐帧统计。
    """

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


def write_summary_md(path, run_time, args, summaries, distance_csv, frame_csv):
    """生成面向人工阅读的 Markdown 测试摘要。

    Markdown 摘要用于快速查看测试场景、配置和每个距离点的关键结果。
    详细逐帧数据仍以 CSV 为准。

    参数:
        path: summary.md 输出路径。
        run_time: 本次测试时间字符串。
        args: 命令行参数。
        summaries: 所有距离点汇总统计。
        distance_csv: 距离点汇总 CSV 路径。
        frame_csv: 逐帧 CSV 路径。
    """

    with path.open("w", encoding="utf-8") as summary_file:
        summary_file.write("# 测距精度与距离影响测试结果\n\n")
        summary_file.write("## 1. 测试场景\n\n")
        summary_file.write(
            "本次测试采用固定正前方平板目标场景。雷达保持固定，"
            "目标板依次放置在设定距离点，目标板表面尽量垂直于"
            "雷达正前方方向，目标板中心高度与雷达扫描平面一致。\n\n"
        )

        summary_file.write("## 2. 基本配置\n\n")
        summary_file.write(f"- 测试时间: {run_time}\n")
        summary_file.write(f"- 扫描话题: `{args.scan_topic}`\n")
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
            "- 单帧测距估计: 目标点按距离排序后，取 "
            f"min(目标点数, max({NEAR_DISTANCE_MIN_COUNT}, "
            f"ceil({NEAR_DISTANCE_RATIO:.2f} * 目标点数))) "
            "个近距离点的中位数；目标点不足 3 个时使用全部目标点\n"
        )
        summary_file.write(
            "- 测试距离点: "
            + ", ".join(f"{value:.3f} m" for value in args.distances)
            + "\n"
        )

        summary_file.write("\n## 3. 距离点统计\n\n")
        summary_file.write(
            "| 序号 | 真实距离 m | 状态 | 接收帧数 | 有效帧数 | "
            "平均距离 m | 平均误差 m | 误差标准差 m | RMSE m | "
            "P95绝对误差 m | P99绝对误差 m |\n"
        )
        summary_file.write("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n")

        for summary in summaries:
            summary_file.write(
                f"| {summary['test_index']} "
                f"| {summary['true_distance_m']:.3f} "
                f"| {summary['status']} "
                f"| {summary['received_frames']} "
                f"| {summary['valid_frames']} "
                f"| {format_optional(summary['mean_distance_m'])} "
                f"| {format_optional(summary['mean_error_m'])} "
                f"| {format_optional(summary['std_error_m'])} "
                f"| {format_optional(summary['rmse_m'])} "
                f"| {format_optional(summary['p95_abs_error_m'])} "
                f"| {format_optional(summary['p99_abs_error_m'])} |\n"
            )

        summary_file.write("\n## 4. 备注\n\n")
        for summary in summaries:
            if summary["notes"]:
                summary_file.write(
                    f"- 第 {summary['test_index']} 组 "
                    f"({summary['true_distance_m']:.3f} m): "
                    f"{summary['notes']}\n"
                )

        summary_file.write("\n## 5. 输出文件\n\n")
        summary_file.write(f"- 距离点统计: `{distance_csv.name}`\n")
        summary_file.write(f"- 逐帧统计: `{frame_csv.name}`\n")


def main():

    # 解析参数并创建结果目录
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

    # 节点初始化
    rclpy.init()
    node = RangeAccuracySampler(args.scan_topic)

    summaries = []
    all_frame_rows = []

    try:
        total = len(args.distances)
        # 按设定距离点循环：提示摆放目标板、采集帧、统计误差
        for test_index, true_distance in enumerate(args.distances, start=1):
            # 人工把目标板放到指定距离后，再开始该距离点采样。
            action = prompt_for_distance(test_index, total, true_distance, args)

            if action == "quit":
                print("收到退出指令，结束后续距离测试。")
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

    # 退出前释放 ROS 2 资源
    except (KeyboardInterrupt, ExternalShutdownException):
        print("\n收到 Ctrl+C，停止采集并保存已有结果。")

    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()

    # 即使中途 Ctrl+C，也尽量把已经完成的距离点结果保存下来。
    write_distance_summary_csv(distance_csv, summaries)
    write_frame_metrics_csv(frame_csv, all_frame_rows)
    write_summary_md(
        summary_md,
        run_time,
        args,
        summaries,
        distance_csv,
        frame_csv,
    )

    print("\n=== 测试结束 ===")
    print(f"summary_md: {summary_md}")
    print(f"distance_summary_csv: {distance_csv}")
    print(f"frame_metrics_csv: {frame_csv}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
