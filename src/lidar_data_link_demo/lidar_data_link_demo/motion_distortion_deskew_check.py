#!/usr/bin/env python3

import argparse
import csv
import math
import statistics
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import rclpy
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from sensor_msgs.msg import Imu, LaserScan


DEFAULT_SCAN_TOPIC = "/scan"
DEFAULT_IMU_TOPIC = "/imu/data_raw"
DEFAULT_OUTPUT_DIR = "results/motion_distortion_deskew"
DEFAULT_TEST_LABEL = "motion_distortion_deskew"


@dataclass
class MotionState:
    """IMU 积分得到的二维运动状态。

    本脚本服务于去畸变算法、几何指标统计和可视化数据导出，因此保留最基本的
    x/y/yaw/vx/vy。所有状态都以运动采集阶段第一条有效 IMU 为零点，
    默认初始条件为静止。
    """

    stamp_s: float
    x_m: float
    y_m: float
    yaw_rad: float
    vx_m_s: float
    vy_m_s: float


@dataclass
class RoiPoint:
    """LaserScan 中落入 ROI 的单束激光点。"""

    frame_index: int
    scan_stamp_s: float
    beam_index: int
    beam_time_s: float
    reference_time_s: float
    angle_rad: float
    angle_deg: float
    range_m: float
    raw_x_m: float
    raw_y_m: float
    time_increment_s: float


@dataclass
class DeskewedPoint:
    """ROI 点经过 IMU 运动补偿后的结果。"""

    roi_point: RoiPoint
    deskewed_x_m: float
    deskewed_y_m: float
    yaw_delta_rad: float
    translation_x_m: float
    translation_y_m: float
    translation_norm_m: float


def stamp_to_sec(stamp):
    """把 ROS 2 消息时间戳转换成浮点秒。"""

    return stamp.sec + stamp.nanosec * 1e-9


def format_optional(value, digits=9):
    """把数值整理成适合写入 CSV 或终端输出的文本。"""

    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def mean_optional(values):
    """计算均值；输入为空时返回 None。"""

    return statistics.mean(values) if values else None


def safe_label(label):
    """把测试标签转换成适合目录名使用的形式。"""

    cleaned = []
    for char in label:
        if char.isalnum() or char in ("-", "_"):
            cleaned.append(char)
        else:
            cleaned.append("_")
    return "".join(cleaned).strip("_")


def normalize_angle_rad(angle_rad):
    """把角度归一化到 [-pi, pi]。"""

    return math.atan2(math.sin(angle_rad), math.cos(angle_rad))


def angle_in_window(angle_rad, min_deg, max_deg):
    """判断某束激光角度是否位于 ROI 角度范围内。"""

    angle_deg = math.degrees(normalize_angle_rad(angle_rad))
    min_norm = math.degrees(normalize_angle_rad(math.radians(min_deg)))
    max_norm = math.degrees(normalize_angle_rad(math.radians(max_deg)))

    if min_norm <= max_norm:
        return min_norm <= angle_deg <= max_norm
    return angle_deg >= min_norm or angle_deg <= max_norm


def rotate_point(x_m, y_m, yaw_rad):
    """二维点绕原点旋转 yaw_rad。"""

    cos_yaw = math.cos(yaw_rad)
    sin_yaw = math.sin(yaw_rad)
    return (
        cos_yaw * x_m - sin_yaw * y_m,
        sin_yaw * x_m + cos_yaw * y_m,
    )


def ensure_finite(parser, name, value):
    """检查命令行浮点参数必须是有限数。"""

    if not math.isfinite(value):
        parser.error(f"{name} 必须是有限数值，不能是 nan 或 inf。")


class ImuMotionDeskewSampler(Node):
    """同时订阅 LaserScan 和 IMU 的采样节点。"""

    def __init__(self, scan_topic, imu_topic):
        """创建两个订阅器，实际是否缓存由 collect_scan/collect_imu 控制。"""

        super().__init__("motion_distortion_deskew_checker")
        self.scan_messages = []
        self.imu_messages = []
        self.collect_scan = False
        self.collect_imu = False

        self.create_subscription(
            LaserScan,
            scan_topic,
            self.on_scan,
            qos_profile_sensor_data,
        )
        self.create_subscription(
            Imu,
            imu_topic,
            self.on_imu,
            qos_profile_sensor_data,
        )

    def reset(self):
        """清空当前阶段已经缓存的消息。"""

        self.scan_messages = []
        self.imu_messages = []

    def on_scan(self, msg):
        """收到 LaserScan 时，在采集阶段保存整帧消息。"""

        if self.collect_scan:
            self.scan_messages.append(msg)

    def on_imu(self, msg):
        """收到 IMU 时，在采集阶段保存原始消息。"""

        if self.collect_imu:
            self.imu_messages.append(msg)


def parse_args():
    """解析命令行参数。"""

    parser = argparse.ArgumentParser(
        description="IMU 辅助 2D 激光雷达运动畸变去畸变测试"
    )
    parser.add_argument(
        "--scan-topic",
        default=DEFAULT_SCAN_TOPIC,
        help="LaserScan 输入话题，默认 /scan",
    )
    parser.add_argument(
        "--imu-topic",
        default=DEFAULT_IMU_TOPIC,
        help="IMU 输入话题，默认 /imu/data_raw；如需可改为 /imu_raw",
    )
    parser.add_argument(
        "--frames",
        type=int,
        default=600,
        help="计划采集的 LaserScan 帧数",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=70.0,
        help="运动阶段最长采集时间，单位 s",
    )
    parser.add_argument(
        "--static-init-seconds",
        type=float,
        default=2.0,
        help="开始运动前静止采集 IMU 的时间，单位 s",
    )
    parser.add_argument(
        "--settle-seconds",
        type=float,
        default=0.0,
        help="按 Enter 后到正式采集前的等待时间，单位 s",
    )
    parser.add_argument(
        "--board-angle-min-deg",
        type=float,
        default=-180.0,
        help="ROI 最小角度，单位 deg",
    )
    parser.add_argument(
        "--board-angle-max-deg",
        type=float,
        default=180.0,
        help="ROI 最大角度，单位 deg",
    )
    parser.add_argument(
        "--board-distance-min-m",
        type=float,
        default=0.40,
        help="ROI 最小距离，单位 m",
    )
    parser.add_argument(
        "--board-distance-max-m",
        type=float,
        default=1.50,
        help="ROI 最大距离，单位 m",
    )
    parser.add_argument(
        "--scan-time-reference",
        choices=["first", "middle", "last"],
        default="last",
        help=(
            "LaserScan.header.stamp 对应第一束、中间束还是最后一束；"
            "同时作为去畸变统一参考时刻，默认 last"
        ),
    )
    parser.add_argument(
        "--scan-rotation-direction",
        choices=["clockwise", "counterclockwise"],
        default="clockwise",
        help=(
            "激光雷达真实物理旋转方向，默认 clockwise。脚本会根据该"
            "方向判断 ranges 是否需要按时间顺序重排"
        ),
    )
    parser.add_argument(
        "--first-beam-angle-deg",
        type=float,
        default=0.0,
        help="第一束激光对应的真实角度，单位 deg，默认 0.0",
    )
    parser.add_argument(
        "--translation-compensation",
        choices=["none", "imu_accel"],
        default="none",
        help=(
            "平移补偿来源，默认 none：只做 IMU yaw 旋转补偿；"
            "imu_accel 表示使用 IMU x/y 加速度积分得到的平移补偿"
        ),
    )
    parser.add_argument(
        "--output-dir",
        default=DEFAULT_OUTPUT_DIR,
        help=f"结果输出根目录，默认 {DEFAULT_OUTPUT_DIR}",
    )
    parser.add_argument(
        "--test-label",
        default=DEFAULT_TEST_LABEL,
        help=f"测试标签，默认 {DEFAULT_TEST_LABEL}",
    )

    args = parser.parse_args()
    validate_args(parser, args)
    return args


def validate_args(parser, args):
    """检查命令行参数的基本合法性。"""

    if args.frames <= 0:
        parser.error("--frames 必须大于 0。")
    if args.timeout <= 0.0:
        parser.error("--timeout 必须大于 0。")
    if args.static_init_seconds <= 0.0:
        parser.error("--static-init-seconds 必须大于 0。")
    if args.settle_seconds < 0.0:
        parser.error("--settle-seconds 不能为负数。")
    if args.board_distance_min_m < 0.0:
        parser.error("--board-distance-min-m 不能为负数。")
    if args.board_distance_max_m <= args.board_distance_min_m:
        parser.error("--board-distance-max-m 必须大于 --board-distance-min-m。")

    for name in (
        "timeout",
        "static_init_seconds",
        "settle_seconds",
        "board_angle_min_deg",
        "board_angle_max_deg",
        "board_distance_min_m",
        "board_distance_max_m",
        "first_beam_angle_deg",
    ):
        ensure_finite(parser, f"--{name.replace('_', '-')}", getattr(args, name))


def print_scene_instruction(args):
    """打印当前测试配置和人工操作提示。"""

    print("\n=== IMU 辅助 2D 激光雷达运动畸变去畸变测试 ===")
    print(f"LaserScan 话题: {args.scan_topic}")
    print(f"IMU 话题: {args.imu_topic}")
    print("工况提示: 从静止开始，按当前测试计划平稳执行运动。")
    print(
        "ROI: "
        f"{args.board_angle_min_deg:.1f} deg 到 "
        f"{args.board_angle_max_deg:.1f} deg, "
        f"{args.board_distance_min_m:.2f} m 到 "
        f"{args.board_distance_max_m:.2f} m"
    )
    print(
        "时间参考: "
        f"scan_time_reference={args.scan_time_reference}；"
        "LaserScan.header.stamp 同时作为去畸变统一参考时刻"
    )
    print(
        "扫描顺序: "
        f"rotation_direction={args.scan_rotation_direction}, "
        f"first_beam_angle={args.first_beam_angle_deg:.1f} deg"
    )
    print(f"平移补偿: translation_compensation={args.translation_compensation}")


def wait_for_enter(message):
    """等待人工确认后继续。"""

    print(message)

    try:
        input("> ")
    except EOFError:
        print("未检测到交互输入，自动继续。")


def collect_static_imu(node, duration_s):
    """采集静止阶段 IMU 数据，用于估计内部去畸变零偏。"""

    node.reset()
    node.collect_scan = False
    node.collect_imu = True
    deadline = time.monotonic() + duration_s

    while rclpy.ok() and time.monotonic() < deadline:
        rclpy.spin_once(node, timeout_sec=0.1)

    node.collect_imu = False
    return list(node.imu_messages)


def collect_motion_data(node, frames, timeout):
    """采集运动阶段 LaserScan 和 IMU 数据。"""

    node.reset()
    node.collect_scan = True
    node.collect_imu = True
    deadline = time.monotonic() + timeout

    while (
        rclpy.ok()
        and len(node.scan_messages) < frames
        and time.monotonic() < deadline
    ):
        rclpy.spin_once(node, timeout_sec=0.1)

    node.collect_scan = False
    node.collect_imu = False
    return list(node.scan_messages), list(node.imu_messages)


def estimate_imu_bias(static_imu_messages):
    """用静止阶段 IMU 均值估计零偏。

    这个零偏只用于内部积分和去畸变。imu_raw.csv 仍然写原始
    IMU 数值，不写 orientation，也不写修正后的 IMU 值。
    """

    if not static_imu_messages:
        return {
            "static_imu_count": 0,
            "mean_gyro_z_rad_s": 0.0,
            "mean_accel_x_m_s2": 0.0,
            "mean_accel_y_m_s2": 0.0,
        }

    gyro_z_values = [
        msg.angular_velocity.z
        for msg in static_imu_messages
        if math.isfinite(msg.angular_velocity.z)
    ]
    accel_x_values = [
        msg.linear_acceleration.x
        for msg in static_imu_messages
        if math.isfinite(msg.linear_acceleration.x)
    ]
    accel_y_values = [
        msg.linear_acceleration.y
        for msg in static_imu_messages
        if math.isfinite(msg.linear_acceleration.y)
    ]

    if not gyro_z_values or not accel_x_values or not accel_y_values:
        return {
            "static_imu_count": len(static_imu_messages),
            "mean_gyro_z_rad_s": 0.0,
            "mean_accel_x_m_s2": 0.0,
            "mean_accel_y_m_s2": 0.0,
        }

    return {
        "static_imu_count": len(static_imu_messages),
        "mean_gyro_z_rad_s": statistics.mean(gyro_z_values),
        "mean_accel_x_m_s2": statistics.mean(accel_x_values),
        "mean_accel_y_m_s2": statistics.mean(accel_y_values),
    }


def raw_imu_values_for_integration(msg):
    """提取参与二维积分的 IMU 原始分量。"""

    return (
        msg.angular_velocity.z,
        msg.linear_acceleration.x,
        msg.linear_acceleration.y,
    )


def corrected_imu_values(msg, bias):
    """从 IMU 原始读数中扣除静止均值，得到用于积分的近似运动量。"""

    omega_z, accel_x, accel_y = raw_imu_values_for_integration(msg)
    return (
        omega_z - bias["mean_gyro_z_rad_s"],
        accel_x - bias["mean_accel_x_m_s2"],
        accel_y - bias["mean_accel_y_m_s2"],
    )


def integrate_imu_trajectory(imu_messages, bias):
    """从静止初值开始积分 IMU，得到二维相对运动轨迹。

    初始条件固定为：
        x = 0, y = 0, yaw = 0, vx = 0, vy = 0

    角速度积分得到 yaw；x/y 加速度先按当前 yaw 旋到起始坐标系，再做
    速度和位移积分。这个方法适合短时间可视化去畸变，不适合长时间
    精确定位。
    """

    valid_messages = [
        msg
        for msg in imu_messages
        if math.isfinite(stamp_to_sec(msg.header.stamp))
        and math.isfinite(msg.angular_velocity.z)
        and math.isfinite(msg.linear_acceleration.x)
        and math.isfinite(msg.linear_acceleration.y)
    ]
    valid_messages.sort(key=lambda msg: stamp_to_sec(msg.header.stamp))

    if not valid_messages:
        return []

    first_time = stamp_to_sec(valid_messages[0].header.stamp)
    states = [MotionState(first_time, 0.0, 0.0, 0.0, 0.0, 0.0)]

    for previous_msg, current_msg in zip(valid_messages[:-1], valid_messages[1:]):
        previous_time = stamp_to_sec(previous_msg.header.stamp)
        current_time = stamp_to_sec(current_msg.header.stamp)
        dt = current_time - previous_time

        if dt <= 0.0 or not math.isfinite(dt):
            continue

        previous_state = states[-1]
        omega_prev, accel_x_prev, accel_y_prev = corrected_imu_values(
            previous_msg,
            bias,
        )
        omega_curr, accel_x_curr, accel_y_curr = corrected_imu_values(
            current_msg,
            bias,
        )

        omega_mid = 0.5 * (omega_prev + omega_curr)
        accel_body_x = 0.5 * (accel_x_prev + accel_x_curr)
        accel_body_y = 0.5 * (accel_y_prev + accel_y_curr)

        yaw_mid = previous_state.yaw_rad + 0.5 * omega_mid * dt
        accel_world_x, accel_world_y = rotate_point(
            accel_body_x,
            accel_body_y,
            yaw_mid,
        )

        next_x = (
            previous_state.x_m
            + previous_state.vx_m_s * dt
            + 0.5 * accel_world_x * dt * dt
        )
        next_y = (
            previous_state.y_m
            + previous_state.vy_m_s * dt
            + 0.5 * accel_world_y * dt * dt
        )
        next_vx = previous_state.vx_m_s + accel_world_x * dt
        next_vy = previous_state.vy_m_s + accel_world_y * dt
        next_yaw = previous_state.yaw_rad + omega_mid * dt

        states.append(MotionState(
            current_time,
            next_x,
            next_y,
            next_yaw,
            next_vx,
            next_vy,
        ))

    return states


def interpolate_motion_state(states, stamp_s):
    """在 IMU 积分轨迹中按时间线性插值。"""

    if not states or stamp_s < states[0].stamp_s or stamp_s > states[-1].stamp_s:
        return None

    if stamp_s == states[0].stamp_s:
        return states[0]
    if stamp_s == states[-1].stamp_s:
        return states[-1]

    low = 0
    high = len(states) - 1
    while high - low > 1:
        middle = (low + high) // 2
        if states[middle].stamp_s <= stamp_s:
            low = middle
        else:
            high = middle

    before = states[low]
    after = states[high]
    interval = after.stamp_s - before.stamp_s
    if interval <= 0.0:
        return before

    ratio = (stamp_s - before.stamp_s) / interval

    def lerp(a, b):
        return a * (1.0 - ratio) + b * ratio

    return MotionState(
        stamp_s,
        lerp(before.x_m, after.x_m),
        lerp(before.y_m, after.y_m),
        lerp(before.yaw_rad, after.yaw_rad),
        lerp(before.vx_m_s, after.vx_m_s),
        lerp(before.vy_m_s, after.vy_m_s),
    )


def estimate_time_increment(scan_msg, previous_scan_msg=None):
    """估计 LaserScan 内相邻两束激光的采样时间间隔。"""

    point_count = len(scan_msg.ranges)
    if point_count <= 1:
        return None

    if math.isfinite(scan_msg.time_increment) and scan_msg.time_increment > 0.0:
        return scan_msg.time_increment

    if math.isfinite(scan_msg.scan_time) and scan_msg.scan_time > 0.0:
        return scan_msg.scan_time / (point_count - 1)

    if previous_scan_msg is not None:
        dt = stamp_to_sec(scan_msg.header.stamp) - stamp_to_sec(
            previous_scan_msg.header.stamp
        )
        if math.isfinite(dt) and dt > 0.0:
            return dt / (point_count - 1)

    return None


def compute_scan_times(scan_msg, time_increment, args):
    """计算每束激光的采样时刻和本帧统一参考时刻。

    --scan-time-reference 描述 LaserScan.header.stamp 是第一束、中间束
    还是最后一束的时刻。脚本保持这个设定：header.stamp 也就是去畸变
    后所有点统一到的参考时刻。
    """

    point_count = len(scan_msg.ranges)
    if point_count <= 0 or time_increment is None or time_increment <= 0.0:
        return None, None, None

    stamp_s = stamp_to_sec(scan_msg.header.stamp)
    scan_duration = (point_count - 1) * time_increment

    if args.scan_time_reference == "first":
        first_time = stamp_s
    elif args.scan_time_reference == "middle":
        first_time = stamp_s - 0.5 * scan_duration
    elif args.scan_time_reference == "last":
        first_time = stamp_s - scan_duration
    else:
        return None, None, None

    beam_times = [
        first_time + index * time_increment
        for index in range(point_count)
    ]
    reference_time = stamp_s

    return first_time, beam_times, reference_time


def beam_angle_index(scan_msg, point_count, beam_angle_deg):
    """在当前 LaserScan 数组中找到指定真实角度对应的下标。

    公式来自 LaserScan 的标准角度解释：
        angle_i = angle_min + i * angle_increment

    因此：
        i = round((target_angle - angle_min) / angle_increment)

    对 0~360 表达，0 度通常为 0；对 -180~180 表达，0 度通常在数组
    中间。取模是为了兼容完整 360 度扫描的首尾环绕。
    """

    target_angle_rad = math.radians(beam_angle_deg)
    return int(
        round((target_angle_rad - scan_msg.angle_min) / scan_msg.angle_increment)
    ) % point_count


def reorder_from_first_beam(values, first_index, rotation_direction):
    """从第一束激光开始，按物理旋转方向重排数组。

    重排后 new[0] 对应第一束激光，new[1] 对应第二束激光，后续下标
    递增时可近似视为真实出光时间顺序。
    """

    point_count = len(values)
    if rotation_direction == "clockwise":
        step = -1
    else:
        step = 1

    return [
        values[(first_index + step * time_index) % point_count]
        for time_index in range(point_count)
    ]


def desired_angle_increment(angle_increment, rotation_direction):
    """根据雷达物理旋转方向确定重排后的角度分辨率符号。"""

    if rotation_direction == "clockwise":
        return -abs(angle_increment)
    return abs(angle_increment)


def scan_already_matches_time_order(first_index, angle_increment, rotation_direction):
    """判断当前 LaserScan 数组是否已经符合声明的出光时间顺序。"""

    if first_index != 0:
        return False
    if rotation_direction == "clockwise":
        return angle_increment < 0.0
    return angle_increment > 0.0


def correct_scan_order_from_first_beam(scan_messages, args):
    """按第一束角度和物理旋转方向修正 LaserScan 数组顺序。

    用户只需要描述两个物理事实：
    1. 雷达真实旋转方向是顺时针还是逆时针；
    2. 第一束激光对应哪个真实角度。

    脚本先在当前 LaserScan 数组中找到第一束激光的下标，再判断当前
    ranges 是否已经符合时间顺序。若不符合，则从该下标开始按物理旋转
    方向重排 ranges/intensities，并同步设置 angle_min、angle_increment
    和 angle_max。
    """

    reordered_frames = 0
    already_time_order_frames = 0
    skipped_frames = 0
    first_indices = []
    modes = set()

    for scan_msg in scan_messages:
        point_count = len(scan_msg.ranges)
        angle_increment = scan_msg.angle_increment

        if point_count <= 1:
            skipped_frames += 1
            continue
        if not math.isfinite(angle_increment) or angle_increment == 0.0:
            skipped_frames += 1
            continue
        if not math.isfinite(scan_msg.angle_min):
            skipped_frames += 1
            continue

        first_index = beam_angle_index(
            scan_msg,
            point_count,
            args.first_beam_angle_deg,
        )
        new_angle_increment = desired_angle_increment(
            angle_increment,
            args.scan_rotation_direction,
        )

        first_indices.append(first_index)

        if scan_already_matches_time_order(
            first_index,
            angle_increment,
            args.scan_rotation_direction,
        ):
            already_time_order_frames += 1
            modes.add("already_time_order")
            continue

        scan_msg.ranges = reorder_from_first_beam(
            list(scan_msg.ranges),
            first_index,
            args.scan_rotation_direction,
        )
        if len(scan_msg.intensities) == point_count:
            scan_msg.intensities = reorder_from_first_beam(
                list(scan_msg.intensities),
                first_index,
                args.scan_rotation_direction,
            )

        scan_msg.angle_min = math.radians(args.first_beam_angle_deg)
        scan_msg.angle_increment = new_angle_increment
        scan_msg.angle_max = (
            scan_msg.angle_min
            + (point_count - 1) * new_angle_increment
        )
        reordered_frames += 1
        modes.add(f"{args.scan_rotation_direction}_first_beam_time_order")

    if modes:
        mode = "+".join(sorted(modes))
    else:
        mode = "no_valid_scan_frames"

    return {
        "mode": mode,
        "rotation_direction": args.scan_rotation_direction,
        "first_beam_angle_deg": args.first_beam_angle_deg,
        "reordered_frames": reordered_frames,
        "already_time_order_frames": already_time_order_frames,
        "skipped_frames": skipped_frames,
        "first_index": first_indices[0] if first_indices else None,
        "first_index_min": min(first_indices) if first_indices else None,
        "first_index_max": max(first_indices) if first_indices else None,
    }


def extract_roi_points(scan_msg, previous_scan_msg, args, frame_index):
    """从一帧 LaserScan 中提取 ROI 内的原始点。"""

    time_increment = estimate_time_increment(scan_msg, previous_scan_msg)
    _, beam_times, reference_time = compute_scan_times(scan_msg, time_increment, args)
    if beam_times is None:
        return [], "invalid_scan_timing"

    roi_points = []
    scan_stamp_s = stamp_to_sec(scan_msg.header.stamp)

    for beam_index, distance in enumerate(scan_msg.ranges):
        if not math.isfinite(distance):
            continue
        if distance < scan_msg.range_min or distance > scan_msg.range_max:
            continue

        angle_rad = scan_msg.angle_min + beam_index * scan_msg.angle_increment
        if not angle_in_window(
            angle_rad,
            args.board_angle_min_deg,
            args.board_angle_max_deg,
        ):
            continue
        if distance < args.board_distance_min_m:
            continue
        if distance > args.board_distance_max_m:
            continue

        raw_x = distance * math.cos(angle_rad)
        raw_y = distance * math.sin(angle_rad)

        roi_points.append(RoiPoint(
            frame_index=frame_index,
            scan_stamp_s=scan_stamp_s,
            beam_index=beam_index,
            beam_time_s=beam_times[beam_index],
            reference_time_s=reference_time,
            angle_rad=angle_rad,
            angle_deg=math.degrees(normalize_angle_rad(angle_rad)),
            range_m=distance,
            raw_x_m=raw_x,
            raw_y_m=raw_y,
            time_increment_s=time_increment,
        ))

    return roi_points, "ok"


def deskew_roi_points(roi_points, motion_states, args):
    """把 ROI 原始点统一补偿到各自 LaserScan.header.stamp 参考时刻。"""

    deskewed_points = []
    skipped_count = 0

    for roi_point in roi_points:
        beam_state = interpolate_motion_state(motion_states, roi_point.beam_time_s)
        reference_state = interpolate_motion_state(
            motion_states,
            roi_point.reference_time_s,
        )

        if beam_state is None or reference_state is None:
            skipped_count += 1
            continue

        yaw_delta = reference_state.yaw_rad - beam_state.yaw_rad
        rotated_x, rotated_y = rotate_point(
            roi_point.raw_x_m,
            roi_point.raw_y_m,
            -yaw_delta,
        )

        if args.translation_compensation == "imu_accel":
            delta_x = beam_state.x_m - reference_state.x_m
            delta_y = beam_state.y_m - reference_state.y_m
            delta_ref_x, delta_ref_y = rotate_point(
                delta_x,
                delta_y,
                -reference_state.yaw_rad,
            )
        else:
            delta_ref_x = 0.0
            delta_ref_y = 0.0

        deskewed_points.append(DeskewedPoint(
            roi_point=roi_point,
            deskewed_x_m=rotated_x + delta_ref_x,
            deskewed_y_m=rotated_y + delta_ref_y,
            yaw_delta_rad=yaw_delta,
            translation_x_m=delta_ref_x,
            translation_y_m=delta_ref_y,
            translation_norm_m=math.hypot(delta_ref_x, delta_ref_y),
        ))

    return deskewed_points, skipped_count


def write_imu_raw_csv(path, static_imu_messages, motion_imu_messages):
    """写 IMU 原始数据，不写 orientation 字段。

    静止初始化和运动采集都属于本次测试用到的 IMU 原始数据，因此用
    phase 字段区分来源，数值本身不做零偏扣除或符号修正。
    """

    fields = [
        "phase",
        "imu_index",
        "phase_index",
        "stamp_s",
        "angular_velocity_x_rad_s",
        "angular_velocity_y_rad_s",
        "angular_velocity_z_rad_s",
        "linear_acceleration_x_m_s2",
        "linear_acceleration_y_m_s2",
        "linear_acceleration_z_m_s2",
    ]

    with path.open("w", newline="", encoding="utf-8") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=fields)
        writer.writeheader()
        all_messages = [
            ("static_init", msg)
            for msg in static_imu_messages
        ] + [
            ("motion", msg)
            for msg in motion_imu_messages
        ]
        phase_counts = {"static_init": 0, "motion": 0}

        for imu_index, (phase, msg) in enumerate(all_messages):
            phase_index = phase_counts[phase]
            phase_counts[phase] += 1
            writer.writerow({
                "phase": phase,
                "imu_index": imu_index,
                "phase_index": phase_index,
                "stamp_s": format_optional(stamp_to_sec(msg.header.stamp)),
                "angular_velocity_x_rad_s": format_optional(msg.angular_velocity.x),
                "angular_velocity_y_rad_s": format_optional(msg.angular_velocity.y),
                "angular_velocity_z_rad_s": format_optional(msg.angular_velocity.z),
                "linear_acceleration_x_m_s2": format_optional(
                    msg.linear_acceleration.x
                ),
                "linear_acceleration_y_m_s2": format_optional(
                    msg.linear_acceleration.y
                ),
                "linear_acceleration_z_m_s2": format_optional(
                    msg.linear_acceleration.z
                ),
            })


def write_scan_roi_raw_points_csv(path, roi_points):
    """写 ROI 内所有原始 LaserScan 点，供可视化使用。"""

    fields = [
        "frame_index",
        "scan_stamp_s",
        "beam_index",
        "beam_time_s",
        "reference_time_s",
        "time_increment_s",
        "angle_rad",
        "angle_deg",
        "range_m",
        "raw_x_m",
        "raw_y_m",
    ]

    with path.open("w", newline="", encoding="utf-8") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=fields)
        writer.writeheader()
        for point in roi_points:
            writer.writerow({
                "frame_index": point.frame_index,
                "scan_stamp_s": format_optional(point.scan_stamp_s),
                "beam_index": point.beam_index,
                "beam_time_s": format_optional(point.beam_time_s),
                "reference_time_s": format_optional(point.reference_time_s),
                "time_increment_s": format_optional(point.time_increment_s),
                "angle_rad": format_optional(point.angle_rad),
                "angle_deg": format_optional(point.angle_deg),
                "range_m": format_optional(point.range_m),
                "raw_x_m": format_optional(point.raw_x_m),
                "raw_y_m": format_optional(point.raw_y_m),
            })


def write_scan_roi_deskewed_points_csv(path, deskewed_points):
    """写 ROI 内成功完成去畸变的 LaserScan 点。"""

    fields = [
        "frame_index",
        "scan_stamp_s",
        "beam_index",
        "beam_time_s",
        "reference_time_s",
        "time_increment_s",
        "angle_rad",
        "angle_deg",
        "range_m",
        "raw_x_m",
        "raw_y_m",
        "deskewed_x_m",
        "deskewed_y_m",
        "yaw_delta_rad",
        "yaw_delta_deg",
        "translation_x_m",
        "translation_y_m",
        "translation_norm_m",
    ]

    with path.open("w", newline="", encoding="utf-8") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=fields)
        writer.writeheader()
        for point in deskewed_points:
            roi_point = point.roi_point
            writer.writerow({
                "frame_index": roi_point.frame_index,
                "scan_stamp_s": format_optional(roi_point.scan_stamp_s),
                "beam_index": roi_point.beam_index,
                "beam_time_s": format_optional(roi_point.beam_time_s),
                "reference_time_s": format_optional(roi_point.reference_time_s),
                "time_increment_s": format_optional(roi_point.time_increment_s),
                "angle_rad": format_optional(roi_point.angle_rad),
                "angle_deg": format_optional(roi_point.angle_deg),
                "range_m": format_optional(roi_point.range_m),
                "raw_x_m": format_optional(roi_point.raw_x_m),
                "raw_y_m": format_optional(roi_point.raw_y_m),
                "deskewed_x_m": format_optional(point.deskewed_x_m),
                "deskewed_y_m": format_optional(point.deskewed_y_m),
                "yaw_delta_rad": format_optional(point.yaw_delta_rad),
                "yaw_delta_deg": format_optional(math.degrees(point.yaw_delta_rad)),
                "translation_x_m": format_optional(point.translation_x_m),
                "translation_y_m": format_optional(point.translation_y_m),
                "translation_norm_m": format_optional(point.translation_norm_m),
            })


def collect_roi_and_deskew(scan_messages, motion_states, args):
    """遍历全部 LaserScan，生成 ROI 原始点和去畸变点。"""

    all_roi_points = []
    all_deskewed_points = []
    invalid_timing_frames = 0
    skipped_without_imu = 0
    previous_scan_msg = None

    for frame_index, scan_msg in enumerate(scan_messages):
        roi_points, status = extract_roi_points(
            scan_msg,
            previous_scan_msg,
            args,
            frame_index,
        )
        previous_scan_msg = scan_msg

        if status != "ok":
            invalid_timing_frames += 1
            continue

        all_roi_points.extend(roi_points)
        deskewed_points, skipped_count = deskew_roi_points(
            roi_points,
            motion_states,
            args,
        )
        all_deskewed_points.extend(deskewed_points)
        skipped_without_imu += skipped_count

    return {
        "roi_points": all_roi_points,
        "deskewed_points": all_deskewed_points,
        "invalid_timing_frames": invalid_timing_frames,
        "skipped_without_imu": skipped_without_imu,
    }


def fit_line(points):
    """用二维 PCA 拟合直线，并返回点到直线的残差。

    输入 points 为 [(x, y), ...]。函数用点云协方差矩阵的最小特征值
    方向作为直线法向量，再计算每个点到拟合直线的带符号距离。
    若点数不足或协方差退化，则返回 None。
    """

    if len(points) < 2:
        return None

    mean_x = statistics.mean(point[0] for point in points)
    mean_y = statistics.mean(point[1] for point in points)
    centered = [
        (point[0] - mean_x, point[1] - mean_y)
        for point in points
    ]

    cov_xx = statistics.mean(x * x for x, _ in centered)
    cov_xy = statistics.mean(x * y for x, y in centered)
    cov_yy = statistics.mean(y * y for _, y in centered)

    trace = cov_xx + cov_yy
    determinant_term = math.sqrt(
        max(
            0.0,
            (cov_xx - cov_yy) * (cov_xx - cov_yy)
            + 4.0 * cov_xy * cov_xy,
        )
    )
    lambda_min = 0.5 * (trace - determinant_term)

    if not math.isfinite(lambda_min):
        return None

    if abs(cov_xy) > 1e-12 or abs(lambda_min - cov_xx) > 1e-12:
        normal_x = cov_xy
        normal_y = lambda_min - cov_xx
    else:
        normal_x = 1.0
        normal_y = 0.0

    norm = math.hypot(normal_x, normal_y)
    if norm <= 1e-12:
        return None

    normal_x /= norm
    normal_y /= norm

    residuals = [
        x * normal_x + y * normal_y
        for x, y in centered
    ]

    return {
        "centroid_x_m": mean_x,
        "centroid_y_m": mean_y,
        "normal_x": normal_x,
        "normal_y": normal_y,
        "residuals": residuals,
    }


def compute_line_metrics(points):
    """计算 ROI 点直线拟合 RMSE 和点云带宽。

    这里的带宽使用拟合直线法向残差的最大值减最小值，表示点云在
    拟合直线法向上的整体厚度；不再输出 P95 残差类指标。
    """

    line = fit_line(points)
    if line is None:
        return None

    residuals = line["residuals"]
    rmse = math.sqrt(statistics.mean(value * value for value in residuals))
    band_width = max(residuals) - min(residuals) if residuals else None

    return {
        "line_rmse_m": rmse,
        "band_width_m": band_width,
    }


def build_frame_metrics(scan_messages, roi_points, deskewed_points):
    """基于每帧 ROI 原始点和去畸变点生成精简几何指标。"""

    raw_points_by_frame = {}
    deskewed_points_by_frame = {}

    for point in roi_points:
        raw_points_by_frame.setdefault(point.frame_index, []).append(point)

    for point in deskewed_points:
        frame_index = point.roi_point.frame_index
        deskewed_points_by_frame.setdefault(frame_index, []).append(point)

    rows = []
    for frame_index in range(len(scan_messages)):
        raw_points = raw_points_by_frame.get(frame_index, [])
        deskewed_frame_points = deskewed_points_by_frame.get(frame_index, [])

        raw_xy = [
            (point.raw_x_m, point.raw_y_m)
            for point in raw_points
        ]
        deskewed_xy = [
            (point.deskewed_x_m, point.deskewed_y_m)
            for point in deskewed_frame_points
        ]

        raw_metrics = compute_line_metrics(raw_xy)
        deskewed_metrics = compute_line_metrics(deskewed_xy)

        raw_rmse = (
            raw_metrics["line_rmse_m"]
            if raw_metrics is not None
            else None
        )
        deskewed_rmse = (
            deskewed_metrics["line_rmse_m"]
            if deskewed_metrics is not None
            else None
        )
        improvement_ratio = (
            (raw_rmse - deskewed_rmse) / raw_rmse
            if raw_rmse is not None
            and deskewed_rmse is not None
            and raw_rmse > 0.0
            else None
        )

        timing_source = raw_points[0] if raw_points else None
        rows.append({
            "frame_index": frame_index,
            "raw_point_count": len(raw_points),
            "deskewed_point_count": len(deskewed_frame_points),
            "time_increment_s": (
                timing_source.time_increment_s
                if timing_source is not None
                else None
            ),
            "reference_time_s": (
                timing_source.reference_time_s
                if timing_source is not None
                else None
            ),
            "raw_line_rmse_m": raw_rmse,
            "deskewed_line_rmse_m": deskewed_rmse,
            "raw_band_width_m": (
                raw_metrics["band_width_m"]
                if raw_metrics is not None
                else None
            ),
            "deskewed_band_width_m": (
                deskewed_metrics["band_width_m"]
                if deskewed_metrics is not None
                else None
            ),
            "improvement_ratio": improvement_ratio,
        })

    return rows


def summarize_frame_metrics(frame_rows, received_frames):
    """汇总所有能同时计算 raw/deskewed 几何指标的帧。"""

    metric_rows = [
        row for row in frame_rows
        if row["raw_line_rmse_m"] is not None
        and row["deskewed_line_rmse_m"] is not None
    ]
    raw_rmse_values = [row["raw_line_rmse_m"] for row in metric_rows]
    deskewed_rmse_values = [
        row["deskewed_line_rmse_m"]
        for row in metric_rows
    ]
    improvement_values = [
        row["improvement_ratio"]
        for row in metric_rows
        if row["improvement_ratio"] is not None
    ]

    return {
        "received_frames": received_frames,
        "metric_frames": len(metric_rows),
        "metric_frame_rate": (
            len(metric_rows) / received_frames
            if received_frames > 0
            else 0.0
        ),
        "mean_raw_line_rmse_m": mean_optional(raw_rmse_values),
        "mean_deskewed_line_rmse_m": mean_optional(deskewed_rmse_values),
        "median_raw_line_rmse_m": (
            statistics.median(raw_rmse_values)
            if raw_rmse_values
            else None
        ),
        "median_deskewed_line_rmse_m": (
            statistics.median(deskewed_rmse_values)
            if deskewed_rmse_values
            else None
        ),
        "mean_improvement_ratio": mean_optional(improvement_values),
    }


def summarize_imu_motion_states(motion_states):
    """汇总 IMU 积分得到的整个运动过程。"""

    if not motion_states:
        return {
            "imu_state_count": 0,
            "imu_duration_s": None,
            "final_x_m": None,
            "final_y_m": None,
            "final_translation_norm_m": None,
            "final_yaw_deg": None,
            "max_translation_norm_m": None,
            "max_abs_yaw_deg": None,
            "max_speed_m_s": None,
        }

    first_state = motion_states[0]
    final_state = motion_states[-1]
    translation_norms = [
        math.hypot(state.x_m, state.y_m)
        for state in motion_states
    ]
    abs_yaws = [abs(state.yaw_rad) for state in motion_states]
    speeds = [
        math.hypot(state.vx_m_s, state.vy_m_s)
        for state in motion_states
    ]
    max_abs_yaw = max(abs_yaws) if abs_yaws else None

    return {
        "imu_state_count": len(motion_states),
        "imu_duration_s": final_state.stamp_s - first_state.stamp_s,
        "final_x_m": final_state.x_m,
        "final_y_m": final_state.y_m,
        "final_translation_norm_m": math.hypot(final_state.x_m, final_state.y_m),
        "final_yaw_deg": math.degrees(final_state.yaw_rad),
        "max_translation_norm_m": max(translation_norms),
        "max_abs_yaw_deg": (
            math.degrees(max_abs_yaw)
            if max_abs_yaw is not None
            else None
        ),
        "max_speed_m_s": max(speeds) if speeds else None,
    }


def write_frame_metrics_csv(path, frame_rows):
    """写每帧精简几何指标。"""

    fields = [
        "frame_index",
        "raw_point_count",
        "deskewed_point_count",
        "time_increment_s",
        "reference_time_s",
        "raw_line_rmse_m",
        "deskewed_line_rmse_m",
        "raw_band_width_m",
        "deskewed_band_width_m",
        "improvement_ratio",
    ]

    with path.open("w", newline="", encoding="utf-8") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=fields)
        writer.writeheader()
        for row in frame_rows:
            writer.writerow({
                field: format_optional(row.get(field))
                for field in fields
            })


def write_summary_md(
    path,
    run_time,
    args,
    bias,
    scan_order_result,
    metric_summary,
    imu_motion_summary,
    imu_raw_csv,
    scan_roi_raw_csv,
    scan_roi_deskewed_csv,
    frame_metrics_csv,
):
    """生成面向人工阅读的 Markdown 结果摘要。"""

    with path.open("w", encoding="utf-8") as summary_file:
        summary_file.write("# IMU 辅助运动去畸变测试结果\n\n")

        summary_file.write("## 1. 测试说明\n\n")
        summary_file.write(
            "本测试使用 LaserScan ROI 内的原始点与 IMU 去畸变后的点进行"
            "几何对比。逐帧指标仅保留直线拟合 RMSE、点云带宽和改善率，"
            "不输出状态统计、P95 残差或逐帧运动补偿量。\n\n"
        )

        summary_file.write("## 2. 基本配置\n\n")
        summary_file.write(f"- 测试时间: {run_time}\n")
        summary_file.write(f"- LaserScan 话题: `{args.scan_topic}`\n")
        summary_file.write(f"- IMU 话题: `{args.imu_topic}`\n")
        summary_file.write(f"- 计划采集帧数: {args.frames}\n")
        summary_file.write(f"- 最长采集时间: {args.timeout:.3f} s\n")
        summary_file.write(
            "- ROI: "
            f"{args.board_angle_min_deg:.3f} deg 到 "
            f"{args.board_angle_max_deg:.3f} deg, "
            f"{args.board_distance_min_m:.3f} m 到 "
            f"{args.board_distance_max_m:.3f} m\n"
        )
        summary_file.write(
            "- 时间参考: "
            f"scan_time_reference={args.scan_time_reference}\n"
        )
        summary_file.write(
            "- 平移补偿: "
            f"translation_compensation={args.translation_compensation}\n"
        )

        summary_file.write("\n## 3. 扫描顺序配置\n\n")
        summary_file.write(
            "| rotation_direction | first_beam_angle_deg | scan_order_mode | "
            "first_beam_index | reordered_frames |\n"
        )
        summary_file.write("| --- | --- | --- | --- | --- |\n")
        summary_file.write(
            f"| {scan_order_result['rotation_direction']} "
            f"| {format_optional(scan_order_result['first_beam_angle_deg'], 3)} "
            f"| {scan_order_result['mode']} "
            f"| {format_optional(scan_order_result['first_index'], 0)} "
            f"| {scan_order_result['reordered_frames']} |\n"
        )

        summary_file.write("\n## 4. IMU 静止初始化\n\n")
        summary_file.write(
            "| static_imu_count | mean_gyro_z_rad_s | "
            "mean_accel_x_m_s2 | mean_accel_y_m_s2 |\n"
        )
        summary_file.write("| --- | --- | --- | --- |\n")
        summary_file.write(
            f"| {format_optional(bias['static_imu_count'])} "
            f"| {format_optional(bias['mean_gyro_z_rad_s'])} "
            f"| {format_optional(bias['mean_accel_x_m_s2'])} "
            f"| {format_optional(bias['mean_accel_y_m_s2'])} |\n"
        )

        summary_file.write("\n## 5. 几何指标汇总\n\n")
        summary_file.write(
            "| received_frames | metric_frames | metric_frame_rate | "
            "mean_raw_line_rmse_m | mean_deskewed_line_rmse_m | "
            "median_raw_line_rmse_m | median_deskewed_line_rmse_m | "
            "mean_improvement_ratio |\n"
        )
        summary_file.write("| --- | --- | --- | --- | --- | --- | --- | --- |\n")
        summary_file.write(
            f"| {metric_summary['received_frames']} "
            f"| {metric_summary['metric_frames']} "
            f"| {format_optional(metric_summary['metric_frame_rate'])} "
            f"| {format_optional(metric_summary['mean_raw_line_rmse_m'])} "
            f"| {format_optional(metric_summary['mean_deskewed_line_rmse_m'])} "
            f"| {format_optional(metric_summary['median_raw_line_rmse_m'])} "
            f"| {format_optional(metric_summary['median_deskewed_line_rmse_m'])} "
            f"| {format_optional(metric_summary['mean_improvement_ratio'])} |\n"
        )

        summary_file.write("\n## 6. IMU 运动估计\n\n")
        summary_file.write(
            "| imu_state_count | imu_duration_s | final_x_m | final_y_m | "
            "final_translation_norm_m | final_yaw_deg | "
            "max_translation_norm_m | max_abs_yaw_deg | max_speed_m_s |\n"
        )
        summary_file.write("| --- | --- | --- | --- | --- | --- | --- | --- | --- |\n")
        summary_file.write(
            f"| {format_optional(imu_motion_summary['imu_state_count'])} "
            f"| {format_optional(imu_motion_summary['imu_duration_s'])} "
            f"| {format_optional(imu_motion_summary['final_x_m'])} "
            f"| {format_optional(imu_motion_summary['final_y_m'])} "
            f"| {format_optional(imu_motion_summary['final_translation_norm_m'])} "
            f"| {format_optional(imu_motion_summary['final_yaw_deg'])} "
            f"| {format_optional(imu_motion_summary['max_translation_norm_m'])} "
            f"| {format_optional(imu_motion_summary['max_abs_yaw_deg'])} "
            f"| {format_optional(imu_motion_summary['max_speed_m_s'])} |\n"
        )

        summary_file.write("\n## 7. 输出文件\n\n")
        summary_file.write(f"- IMU 原始数据: `{imu_raw_csv.name}`\n")
        summary_file.write(f"- ROI 原始点: `{scan_roi_raw_csv.name}`\n")
        summary_file.write(
            f"- ROI 去畸变点: `{scan_roi_deskewed_csv.name}`\n"
        )
        summary_file.write(f"- 逐帧几何指标: `{frame_metrics_csv.name}`\n")


def main():
    """脚本入口：采集、去畸变、写出 CSV 和 Markdown 摘要。"""

    args = parse_args()
    run_time = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    label = safe_label(args.test_label)
    result_dir_name = f"{run_time}_{label}" if label else run_time
    result_dir = Path(args.output_dir) / result_dir_name
    result_dir.mkdir(parents=True, exist_ok=True)

    imu_raw_csv = result_dir / "imu_raw.csv"
    scan_roi_raw_csv = result_dir / "scan_roi_raw_points.csv"
    scan_roi_deskewed_csv = result_dir / "scan_roi_deskewed_points.csv"
    frame_metrics_csv = result_dir / "frame_metrics.csv"
    summary_md = result_dir / "summary.md"

    print_scene_instruction(args)
    print(f"\n结果将保存到: {result_dir}")

    static_imu_messages = []
    scan_messages = []
    imu_messages = []

    rclpy.init()
    node = ImuMotionDeskewSampler(args.scan_topic, args.imu_topic)

    try:
        wait_for_enter(
            "\n请保持机器人完全静止，按 Enter 开始静止 IMU 初始化。",
        )
        static_imu_messages = collect_static_imu(node, args.static_init_seconds)
        bias = estimate_imu_bias(static_imu_messages)

        print("\n=== 静止 IMU 均值 ===")
        print(f"static_imu_count: {bias['static_imu_count']}")
        print(f"mean_gyro_z_rad_s: {format_optional(bias['mean_gyro_z_rad_s'], 6)}")
        print(f"mean_accel_x_m_s2: {format_optional(bias['mean_accel_x_m_s2'], 6)}")
        print(f"mean_accel_y_m_s2: {format_optional(bias['mean_accel_y_m_s2'], 6)}")

        wait_for_enter(
            "\n请从静止开始执行当前运动工况，按 Enter 开始采集。",
        )
        if args.settle_seconds > 0.0:
            print(f"等待开始采集: {args.settle_seconds:.1f} s")
            time.sleep(args.settle_seconds)

        scan_messages, imu_messages = collect_motion_data(
            node,
            args.frames,
            args.timeout,
        )

    except (KeyboardInterrupt, ExternalShutdownException):
        print("\n收到中断，保存已有数据。")
        scan_messages = list(node.scan_messages)
        imu_messages = list(node.imu_messages)
        bias = {
            "static_imu_count": 0,
            "mean_gyro_z_rad_s": 0.0,
            "mean_accel_x_m_s2": 0.0,
            "mean_accel_y_m_s2": 0.0,
        }

    finally:
        node.destroy_node()
        rclpy.shutdown()

    scan_order_result = correct_scan_order_from_first_beam(
        scan_messages,
        args,
    )
    motion_states = integrate_imu_trajectory(imu_messages, bias)
    roi_result = collect_roi_and_deskew(scan_messages, motion_states, args)
    frame_metrics = build_frame_metrics(
        scan_messages,
        roi_result["roi_points"],
        roi_result["deskewed_points"],
    )
    metric_summary = summarize_frame_metrics(frame_metrics, len(scan_messages))
    imu_motion_summary = summarize_imu_motion_states(motion_states)

    write_imu_raw_csv(imu_raw_csv, static_imu_messages, imu_messages)
    write_scan_roi_raw_points_csv(scan_roi_raw_csv, roi_result["roi_points"])
    write_scan_roi_deskewed_points_csv(
        scan_roi_deskewed_csv,
        roi_result["deskewed_points"],
    )
    write_frame_metrics_csv(frame_metrics_csv, frame_metrics)
    write_summary_md(
        summary_md,
        run_time,
        args,
        bias,
        scan_order_result,
        metric_summary,
        imu_motion_summary,
        imu_raw_csv,
        scan_roi_raw_csv,
        scan_roi_deskewed_csv,
        frame_metrics_csv,
    )

    print("\n=== 运动畸变去畸变测试完成 ===")
    print(f"received_scan_frames: {len(scan_messages)}")
    print(f"received_imu_messages: {len(imu_messages)}")
    print(f"scan_order_mode: {scan_order_result['mode']}")
    print(f"scan_rotation_direction: {scan_order_result['rotation_direction']}")
    print(
        "scan_first_beam_angle_deg: "
        f"{format_optional(scan_order_result['first_beam_angle_deg'], 3)}"
    )
    print(
        "scan_first_beam_index: "
        f"{format_optional(scan_order_result['first_index'], 0)}"
    )
    print(
        "scan_first_beam_index_range: "
        f"{format_optional(scan_order_result['first_index_min'], 0)}.."
        f"{format_optional(scan_order_result['first_index_max'], 0)}"
    )
    print(f"scan_reordered_frames: {scan_order_result['reordered_frames']}")
    print(
        "scan_already_time_order_frames: "
        f"{scan_order_result['already_time_order_frames']}"
    )
    print(f"scan_order_skipped_frames: {scan_order_result['skipped_frames']}")
    print(f"translation_compensation: {args.translation_compensation}")
    print(f"motion_state_count: {len(motion_states)}")
    print(f"raw_roi_points: {len(roi_result['roi_points'])}")
    print(f"deskewed_roi_points: {len(roi_result['deskewed_points'])}")
    print(f"metric_frames: {metric_summary['metric_frames']}")
    print(
        "mean_raw_line_rmse_m: "
        f"{format_optional(metric_summary['mean_raw_line_rmse_m'])}"
    )
    print(
        "mean_deskewed_line_rmse_m: "
        f"{format_optional(metric_summary['mean_deskewed_line_rmse_m'])}"
    )
    print(
        "mean_improvement_ratio: "
        f"{format_optional(metric_summary['mean_improvement_ratio'])}"
    )
    print(f"imu_not_covered_roi_points: {roi_result['skipped_without_imu']}")
    print(f"invalid_scan_timing_frames: {roi_result['invalid_timing_frames']}")
    print(f"result_dir: {result_dir}")
    print(f"imu_raw_csv: {imu_raw_csv}")
    print(f"scan_roi_raw_points_csv: {scan_roi_raw_csv}")
    print(f"scan_roi_deskewed_points_csv: {scan_roi_deskewed_csv}")
    print(f"frame_metrics_csv: {frame_metrics_csv}")
    print(f"summary_md: {summary_md}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
