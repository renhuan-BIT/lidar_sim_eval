# lidar_sim_eval

This repository contains a ROS 2 based local evaluation workbench for 2D LiDAR
topic data and engineering checks.

The project does not start, install, configure, or manage LiDAR/IMU hardware
access processes. It subscribes to externally published ROS 2 topics and
evaluates the received `sensor_msgs/msg/LaserScan` and `sensor_msgs/msg/Imu`
data.

The deliverable is intentionally small:

- `src/lidar_data_link_demo`: ROS 2 Python package and command-line checkers.
- `lidar_eval_workbench`: local browser workbench that starts/stops evaluation
  commands, shows logs, and reads generated reports.
- `Dockerfile`: reproducible ROS 2 Humble environment for the evaluation tools.

Generated build folders, logs, historical result CSV files, Gazebo worlds,
hardware access modules, and intermediate debugging scripts are not part of
this delivery package.

## Environment

Recommended runtime:

- Ubuntu 22.04
- ROS 2 Humble
- Python 3.10

The Docker setup below provides this environment automatically.

## Input Topics

Before starting the workbench, make sure another ROS 2 program is already
publishing the required topics.

Default topic names:

- LiDAR scan topic: `/scan`
- IMU topic for motion deskew evaluation: `/imu/data_raw`

You can check available topics with:

```bash
ros2 topic list -t
```

## ROS 2 Communication Settings

When Docker is used, the container and the external ROS 2 publishers must use
the same ROS domain. Check the publisher side first:

```bash
echo ${ROS_DOMAIN_ID:-0}
```

Use that value in `docker run` with `-e ROS_DOMAIN_ID=<id>`. For example, if
the host publisher uses domain `1`, start the container with
`-e ROS_DOMAIN_ID=1`.

If `/scan` is visible in `ros2 topic list -t` inside the container but no scan
data is received, keep Fast DDS on UDPv4 with
`FASTDDS_BUILTIN_TRANSPORTS=UDPv4`. The Dockerfile sets this as a default for
the Docker environment; the run command below also keeps it explicit so the
runtime setting is easy to inspect.

## Run With Docker

Build the image from this directory:

```bash
docker build -t lidar-sim-eval .
```

Start the workbench:

```bash
docker run --rm -it \
  --network host \
  -e ROS_DOMAIN_ID=1 \
  -e ROS_LOCALHOST_ONLY=0 \
  -e FASTDDS_BUILTIN_TRANSPORTS=UDPv4 \
  lidar-sim-eval
```

Then open:

```text
http://127.0.0.1:8765
```

The container uses the host network so it can subscribe to ROS 2 topics that are
already being published on the host or the same ROS 2 network.

Replace `ROS_DOMAIN_ID=1` with the ROS domain used by the external topic
publisher. If the publisher does not set `ROS_DOMAIN_ID`, the usual value is
`0`.

## Run On An Existing ROS 2 Machine

Install ROS 2 Humble first, then build the workspace:

```bash
source /opt/ros/humble/setup.bash
colcon build --symlink-install
source install/setup.bash
```

Start the workbench:

```bash
python3 lidar_eval_workbench/app.py
```

Open:

```text
http://127.0.0.1:8765
```

## Useful ROS 2 Commands

Check whether the expected topics exist:

```bash
ros2 topic list -t
```

Inspect one LiDAR scan sample:

```bash
ros2 topic echo --once /scan
```

Run a short data-link check:

```bash
ros2 run lidar_data_link_demo scan_data_link_check \
  --scan-topic /scan \
  --frames 30 \
  --timeout 8
```

Run a motion deskew data collection using LiDAR and IMU topics:

```bash
ros2 run lidar_data_link_demo motion_distortion_deskew_checker \
  --scan-topic /scan \
  --imu-topic /imu/data_raw
```

List available package executables:

```bash
ros2 pkg executables lidar_data_link_demo
```

## Project Layout

```text
.
├── Dockerfile
├── README.md
├── requirements.txt
├── src/
│   └── lidar_data_link_demo/
└── lidar_eval_workbench/
```

Runtime outputs are generated locally under directories such as `results/` and
`lidar_eval_workbench/workbench_logs/`. These paths are ignored by Git.

## Notes

- The workbench is a local engineering tool, not a hosted web service.
- LiDAR and IMU data must be published by external ROS 2 nodes before running
  the evaluation tools.
- The ROS 2 package metadata still uses placeholder maintainer/license fields;
  update them before public release if needed.

## 中文说明

本仓库提供一个基于 ROS 2 的 2D 激光雷达话题数据评估工作台，用于数据链路、
测距、角度、材质、光照、入射角和运动去畸变等工程检查。

本项目不负责启动、安装、配置或管理雷达/IMU 硬件接入程序。它只订阅外部
已经发布的 ROS 2 话题，并分析收到的 `sensor_msgs/msg/LaserScan` 和
`sensor_msgs/msg/Imu` 数据。

交付内容保持精简：

- `src/lidar_data_link_demo`：ROS 2 Python 功能包和命令行评估工具。
- `lidar_eval_workbench`：本地浏览器工作台，用于启动/停止评估命令、查看
  日志和读取结果报告。
- `Dockerfile`：用于复现 ROS 2 Humble 评估环境。

构建目录、日志、历史结果 CSV、Gazebo worlds、硬件接入程序和调试过程脚本
不属于本交付包。

## 环境

推荐运行环境：

- Ubuntu 22.04
- ROS 2 Humble
- Python 3.10

下面的 Docker 配置会自动提供该环境。

## 输入话题

启动工作台前，请先确认其他 ROS 2 程序已经发布所需话题。

默认话题名：

- 激光雷达扫描话题：`/scan`
- 运动去畸变使用的 IMU 话题：`/imu/data_raw`

可以用下面的命令检查当前话题：

```bash
ros2 topic list -t
```

## ROS 2 通信设置

使用 Docker 时，容器和外部 ROS 2 发布端必须使用同一个 ROS domain。建议先在
发布 `/scan`、`/imu/data_raw` 的环境中检查：

```bash
echo ${ROS_DOMAIN_ID:-0}
```

启动容器时，需要把同一个值传进去，例如发布端使用 domain `1`，容器也应使用
`-e ROS_DOMAIN_ID=1`。

如果在容器内执行 `ros2 topic list -t` 能看到 `/scan`，但实际读不到扫描数据，
通常需要让 Fast DDS 在 Docker 环境中使用 UDPv4：
`FASTDDS_BUILTIN_TRANSPORTS=UDPv4`。Dockerfile 已经把它设为默认值，下面的
启动命令仍然显式写出，方便使用者检查运行环境。

## 使用 Docker 运行

在本目录构建镜像：

```bash
docker build -t lidar-sim-eval .
```

启动工作台：

```bash
docker run --rm -it \
  --network host \
  -e ROS_DOMAIN_ID=1 \
  -e ROS_LOCALHOST_ONLY=0 \
  -e FASTDDS_BUILTIN_TRANSPORTS=UDPv4 \
  lidar-sim-eval
```

然后打开：

```text
http://127.0.0.1:8765
```

容器使用 host 网络，是为了订阅主机或同一 ROS 2 网络中已经发布的话题。

请把 `ROS_DOMAIN_ID=1` 替换成外部话题发布端实际使用的 ROS domain。如果发布
端没有设置 `ROS_DOMAIN_ID`，通常等价于 `0`。

## 在已有 ROS 2 机器上运行

先安装 ROS 2 Humble，然后构建工作空间：

```bash
source /opt/ros/humble/setup.bash
colcon build --symlink-install
source install/setup.bash
```

启动工作台：

```bash
python3 lidar_eval_workbench/app.py
```

浏览器打开：

```text
http://127.0.0.1:8765
```

## 常用 ROS 2 命令

检查预期话题是否存在：

```bash
ros2 topic list -t
```

查看一帧雷达扫描数据：

```bash
ros2 topic echo --once /scan
```

运行短数据链路检查：

```bash
ros2 run lidar_data_link_demo scan_data_link_check \
  --scan-topic /scan \
  --frames 30 \
  --timeout 8
```

使用雷达和 IMU 话题运行运动去畸变数据采集：

```bash
ros2 run lidar_data_link_demo motion_distortion_deskew_checker \
  --scan-topic /scan \
  --imu-topic /imu/data_raw
```

列出功能包可执行入口：

```bash
ros2 pkg executables lidar_data_link_demo
```

## 项目结构

```text
.
├── Dockerfile
├── README.md
├── requirements.txt
├── src/
│   └── lidar_data_link_demo/
└── lidar_eval_workbench/
```

运行结果会在本地生成到 `results/` 和 `lidar_eval_workbench/workbench_logs/`
等目录，这些路径已被 Git 忽略。

## 注意事项

- 工作台是本地工程工具，不是线上 Web 服务。
- 运行评估前，雷达和 IMU 数据必须已经由外部 ROS 2 节点发布。
- ROS 2 功能包元数据仍使用占位 maintainer/license 字段，如需公开发布，
  可以再补正式信息。
