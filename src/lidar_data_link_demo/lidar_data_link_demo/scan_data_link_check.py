import argparse
import csv                  # 写 CSV 表格文件
import math
import statistics           # 提供统计函数
import sys                  # 程序退出码，0表示成功，1表示失败
import time                 # 时间系统
from datetime import datetime   # 生成结果文件夹的时间戳
from pathlib import Path        # 处理文件夹和文件路径

import rclpy
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node                         # 节点基类
from rclpy.qos import qos_profile_sensor_data       # 通信服务质量策略
from sensor_msgs.msg import LaserScan               # 2D激光雷达消息类型


def stamp_to_sec(stamp):
    return stamp.sec + stamp.nanosec * 1e-9

# 节点类
class ScanDataLinkChecker(Node):

    def __init__(self, scan_topic):

        super().__init__("scan_data_link_checker")          # 父类节点名初始化

        self.scan_messages = []

        self.create_subscription(       # 创建订阅器
            LaserScan,                  # 订阅的消息类型
            scan_topic,                 # 订阅的话题名字
            self.on_scan,               # 收到消息后的回调函数
            qos_profile_sensor_data,    # 订阅话题时使用传感器数据 QoS 策略
        )

    def on_scan(self, msg):             # 消息存储回调函数
        self.scan_messages.append(msg)

# 数据整理
def organize_scan_data(messages):
    """整理 /scan 采样数据，返回后续打印和写文件共用的统计结果。"""

    scan_data = {
        "stamps": [],                       # 时间戳
        "dts": [],                          # 相邻帧时间间隔
        "frame_ids": [],                    # 坐标名称
        "point_counts": [],                 # 每一帧的点数
        "finite_counts": [],                # 每一帧的有效点数
        "reverse_count": 0,                 # 回退帧数
        "first_message": None,
        "mean_dt": None,
        "min_dt": None,
        "max_dt": None,
        "std_dt": None,
        "estimated_rate": None,
    }

    if not messages:
        return scan_data

    previous_stamp = None

    for msg in messages:
        current_stamp = stamp_to_sec(msg.header.stamp)
        scan_data["stamps"].append(current_stamp)

        if previous_stamp is not None:
            dt = current_stamp - previous_stamp
            scan_data["dts"].append(dt)
        previous_stamp = current_stamp

        frame_id = msg.header.frame_id
        if frame_id not in scan_data["frame_ids"]:
            scan_data["frame_ids"].append(frame_id)

        point_count = len(msg.ranges)
        if point_count not in scan_data["point_counts"]:
            scan_data["point_counts"].append(point_count)

        finite_count = 0
        for value in msg.ranges:
            if math.isfinite(value):
                finite_count = finite_count + 1
        scan_data["finite_counts"].append(finite_count)

    scan_data["frame_ids"].sort()
    scan_data["point_counts"].sort()
    scan_data["first_message"] = messages[0]

    reverse_count = 0
    for dt in scan_data["dts"]:
        if dt < 0:
            reverse_count = reverse_count + 1
    scan_data["reverse_count"] = reverse_count

    if scan_data["dts"]:
        mean_dt = statistics.mean(scan_data["dts"])
        scan_data["mean_dt"] = mean_dt
        scan_data["min_dt"] = min(scan_data["dts"])
        scan_data["max_dt"] = max(scan_data["dts"])
        scan_data["std_dt"] = statistics.pstdev(scan_data["dts"])

        if mean_dt > 0:
            scan_data["estimated_rate"] = 1.0 / mean_dt
        else:
            scan_data["estimated_rate"] = 0.0

    return scan_data

# 终端打印
def print_scan_summary(args, messages, scan_data):
    """把 /scan 采样摘要打印到终端。"""

    print("\n=== Scan Sample Summary ===")
    print(f"scan_topic: {args.scan_topic}")
    print(f"requested_frames: {args.frames}")
    print(f"timeout_s: {args.timeout:.3f}")
    print(f"received_frames: {len(messages)}")

    if not messages:
        print("sample_status: no LaserScan messages received")
        return

    first = scan_data["first_message"]
    finite_counts = scan_data["finite_counts"]

    print(f"first_stamp_s: {scan_data['stamps'][0]:.6f}")
    print(f"last_stamp_s: {scan_data['stamps'][-1]:.6f}")
    print(f"frame_ids: {scan_data['frame_ids']}")
    print(f"point_count_unique: {scan_data['point_counts']}")
    print(f"finite_points_min_max: {min(finite_counts)}..{max(finite_counts)}")
    print(f"angle_min: {first.angle_min:.6f}")
    print(f"angle_max: {first.angle_max:.6f}")
    print(f"angle_increment: {first.angle_increment:.6f}")
    print(f"timestamp_reverse_count: {scan_data['reverse_count']}")

    if scan_data["dts"]:
        print(f"mean_dt_s: {scan_data['mean_dt']:.6f}")
        print(f"min_dt_s: {scan_data['min_dt']:.6f}")
        print(f"max_dt_s: {scan_data['max_dt']:.6f}")
        print(f"std_dt_s: {scan_data['std_dt']:.6f}")
        print(f"estimated_rate_hz: {scan_data['estimated_rate']:.3f}")
    else:
        print("dt_stats: unavailable, only one frame was received")

# CSV文件
def write_metrics_csv(metrics_path, messages, scan_data):
    """生成逐帧采样数据 CSV 文件。"""

    with metrics_path.open("w", newline="", encoding="utf-8") as csv_file:
        writer = csv.writer(csv_file)
        writer.writerow([
            "frame_index",
            "stamp_s",
            "dt_s",
            "frame_id",
            "point_count",
            "finite_count",
        ])

        for index in range(len(messages)):
            msg = messages[index]

            if index == 0:
                dt_value = ""
            else:
                dt_value = f"{scan_data['dts'][index - 1]:.6f}"

            writer.writerow([
                index,
                f"{scan_data['stamps'][index]:.6f}",
                dt_value,
                msg.header.frame_id,
                len(msg.ranges),
                scan_data["finite_counts"][index],
            ])

# MD文件
def write_summary_md(summary_path, metrics_path, run_time, args, messages, scan_data):
    """生成带中文说明的 Markdown 测试摘要。"""

    with summary_path.open("w", encoding="utf-8") as summary_file:
        summary_file.write("# 数据链路与时间戳测试结果\n\n")
        summary_file.write(
            "本文件由 `scan_data_link_check.py` 自动生成，"
            "用于保存一次 `/scan` 激光雷达数据链路与时间戳采样结果。\n\n"
        )

        summary_file.write("## 1. 基本信息\n\n")
        summary_file.write(f"- 测试时间: {run_time}\n")
        summary_file.write(
            f"- 采样话题 scan_topic: `{args.scan_topic}`，"
            "脚本订阅的 LaserScan 话题。\n"
        )
        summary_file.write(f"- 计划采集帧数 requested_frames: {args.frames}\n")
        summary_file.write(
            f"- 最长等待时间 timeout_s: {args.timeout:.3f} s，"
            "超过该时间仍未采够帧数就停止采样。\n"
        )
        summary_file.write(f"- 实际接收帧数 received_frames: {len(messages)}\n")

        summary_file.write("\n## 2. LaserScan 数据摘要\n\n")

        if messages:
            first = scan_data["first_message"]
            finite_counts = scan_data["finite_counts"]

            summary_file.write(
                f"- 第一帧时间戳 first_stamp_s: {scan_data['stamps'][0]:.6f} s，"
                "来自 `LaserScan.header.stamp`。\n"
            )
            summary_file.write(
                f"- 最后一帧时间戳 last_stamp_s: {scan_data['stamps'][-1]:.6f} s。\n"
            )
            summary_file.write(
                f"- 雷达坐标系 frame_ids: {scan_data['frame_ids']}，"
                "来自 `LaserScan.header.frame_id`。\n"
            )
            summary_file.write(
                f"- 每帧点数 point_count_unique: {scan_data['point_counts']}，"
                "即每帧 `ranges` 数组长度。\n"
            )
            summary_file.write(
                f"- 有效测距点数量范围 finite_points_min_max: "
                f"{min(finite_counts)}..{max(finite_counts)}，"
                "只统计有限数值，不统计 inf 或 nan。\n"
            )
            summary_file.write(
                f"- 扫描起始角 angle_min: {first.angle_min:.6f} rad。\n"
            )
            summary_file.write(
                f"- 扫描结束角 angle_max: {first.angle_max:.6f} rad。\n"
            )
            summary_file.write(
                f"- 角度分辨率 angle_increment: "
                f"{first.angle_increment:.6f} rad。\n"
            )
        else:
            summary_file.write("- 未收到 LaserScan 消息，本次没有可分析的扫描数据。\n")

        summary_file.write("\n## 3. 时间戳统计\n\n")

        if messages:
            summary_file.write(
                f"- 时间戳倒退次数 timestamp_reverse_count: "
                f"{scan_data['reverse_count']}，正常情况下应为 0。\n"
            )

            if scan_data["dts"]:
                summary_file.write(
                    f"- 平均帧间隔 mean_dt_s: {scan_data['mean_dt']:.6f} s。\n"
                )
                summary_file.write(
                    f"- 最小帧间隔 min_dt_s: {scan_data['min_dt']:.6f} s。\n"
                )
                summary_file.write(
                    f"- 最大帧间隔 max_dt_s: {scan_data['max_dt']:.6f} s。\n"
                )
                summary_file.write(
                    f"- 帧间隔标准差 std_dt_s: {scan_data['std_dt']:.6f} s，"
                    "数值越小代表发布周期越稳定。\n"
                )
                summary_file.write(
                    f"- 估计发布频率 estimated_rate_hz: "
                    f"{scan_data['estimated_rate']:.3f} Hz。\n"
                )
            else:
                summary_file.write("- 只收到一帧数据，无法计算相邻帧时间间隔。\n")
        else:
            summary_file.write("- 未收到数据，无法进行时间戳统计。\n")

        summary_file.write("\n## 4. 输出文件\n\n")
        summary_file.write(f"- 测试摘要: `{summary_path.name}`\n")
        summary_file.write(
            f"- 逐帧采样数据: `{metrics_path.name}`，"
            "可用表格软件打开，用于查看每一帧的时间戳和点数。\n"
        )


def main():

    parser = argparse.ArgumentParser()
    parser.add_argument("--scan-topic", default="/scan")            # 默认话题名
    parser.add_argument("--frames", type=int, default=30)           # 收集的帧数
    parser.add_argument("--timeout", type=float, default=8.0)       # 最多等待的秒数
    parser.add_argument(
        "--exit-after-sample",
        action="store_true",
        help="采样并写出结果后立即退出；后台工作台运行时使用。",
    )
    args = parser.parse_args()                  # 所有参数都会放进 args 对象

    # 每次运行都新建一个结果目录，保存本次测试的结果文件。
    # 目录格式示例：
    # results/data_link_timestamp/2026-06-22_18-40-12/
    run_time = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    result_dir = Path("results") / "data_link_timestamp" / run_time
    result_dir.mkdir(parents=True, exist_ok=True)

    summary_path = result_dir / "summary.md"
    metrics_path = result_dir / "scan_metrics.csv"

    rclpy.init()       # 客户端初始化
    node = ScanDataLinkChecker(args.scan_topic)

    try:
        deadline = time.monotonic() + args.timeout

        while (
            rclpy.ok()
            and len(node.scan_messages) < args.frames
            and time.monotonic() < deadline
        ):
            rclpy.spin_once(node, timeout_sec=0.1)

        messages = list(node.scan_messages)
        scan_data = organize_scan_data(messages)

        print_scan_summary(args, messages, scan_data)

        write_metrics_csv(metrics_path, messages, scan_data)
        write_summary_md(
            summary_path,
            metrics_path,
            run_time,
            args,
            messages,
            scan_data,
        )

        print("\n=== Result Files ===")
        print(f"summary_md: {summary_path}")
        print(f"scan_metrics_csv: {metrics_path}")

        if args.exit_after_sample:
            print("\n=== Analysis Finished ===")
            print("采样和结果文件已经生成，节点按参数要求自动退出。")
            return 0

        print("\n=== Node Keep Alive ===")
        print("采样和结果文件已经生成，节点会继续运行，方便用 rqt_graph 查看。")
        print("需要结束时，请在当前终端按 Ctrl+C。")

        while rclpy.ok():
            rclpy.spin_once(node, timeout_sec=0.2)

    except (KeyboardInterrupt, ExternalShutdownException):
        print("\n收到 Ctrl+C，准备退出节点。")

    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()

    print("\n=== Analysis Finished ===")
    return 0


if __name__ == "__main__":
    # sys.exit(main()) 的作用：
    #   运行 main()；
    #   把 main() 返回的 0 或 1 作为整个程序的退出码。
    sys.exit(main())
