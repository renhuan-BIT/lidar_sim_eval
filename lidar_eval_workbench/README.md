# LiDAR Eval Workbench

本目录是 `lidar_sim_eval` 的本地可视化工作台。当前版本遵循一个原则：

```text
工作台只订阅外部已发布的 ROS 2 话题，不启动或管理雷达/IMU 硬件接入程序。
测试逻辑只调用 ROS 2 功能包 lidar_data_link_demo。
工作台只负责页面、进程启动/停止、日志与报告读取。
```

## 输入话题

启动工作台前，请先确认外部 ROS 2 程序已经发布数据。

默认话题：

```text
LiDAR LaserScan: /scan
IMU: /imu/data_raw
```

检查话题：

```bash
ros2 topic list -t
```

检查一帧雷达扫描：

```bash
ros2 topic echo --once /scan
```

## ROS 2 通信注意事项

工作台不处理任何雷达或 IMU 驱动，只读取外部 ROS 2 节点已经发布的
`/scan` 和 `/imu/data_raw`。

如果工作台运行在 Docker 容器里，容器必须和外部话题发布端使用同一个
`ROS_DOMAIN_ID`。先在发布端检查：

```bash
echo ${ROS_DOMAIN_ID:-0}
```

启动容器时传入相同的值，例如：

```bash
docker run --rm -it \
  --network host \
  -e ROS_DOMAIN_ID=1 \
  -e ROS_LOCALHOST_ONLY=0 \
  -e FASTDDS_BUILTIN_TRANSPORTS=UDPv4 \
  lidar-sim-eval
```

如果容器内能看到 `/scan` 话题但读不到数据，优先确认
`FASTDDS_BUILTIN_TRANSPORTS=UDPv4` 是否已经生效。

## 启动工作台

在项目主目录执行：

```bash
python3 lidar_eval_workbench/app.py
```

浏览器打开：

```text
http://127.0.0.1:8765
```

## 关闭工作台

如果再次启动时看到 `端口 8765 已被占用，工作台可能已经在运行。`，可以先查看正在运行的工作台进程：

```bash
pgrep -af "lidar_eval_workbench/app.py"
```

优先使用 `SIGINT` 优雅关闭，等价于在前台按 Ctrl+C：

```bash
pkill -INT -f "lidar_eval_workbench/app.py"
```

如果仍未关闭，可以直接按 PID 结束：

```bash
kill <PID>
```

也可以查看哪个进程占用了 8765 端口：

```bash
ss -ltnp | grep ':8765'
```

最后手段是直接释放 8765 端口：

```bash
fuser -k 8765/tcp
```

## 工作台调用的功能包命令

启动数据链路测试：

```bash
ros2 run lidar_data_link_demo scan_data_link_check \
  --scan-topic /scan \
  --frames 30 \
  --timeout 8
```

启动运动去畸变测试：

```bash
ros2 run lidar_data_link_demo motion_distortion_deskew_checker \
  --scan-topic /scan \
  --imu-topic /imu/data_raw
```

检查节点：

```bash
ros2 node list
```

## 手动关闭 /scan 后台监听

工作台的实时预览会通过下面这类命令临时监听 `/scan`：

```bash
ros2 topic echo --full-length /scan
```

如果页面已经关闭，或不再需要实时预览，但后台仍然残留了这个监听进程，可以用工作台接口手动关闭：

```bash
curl -X POST http://127.0.0.1:8765/api/scan-stream/stop \
  -H 'Content-Type: application/json' \
  -d '{}'
```

也可以先查看再手动杀进程：

```bash
pgrep -af "ros2 topic echo"
kill <PID>
```

如果确认只想清掉 `/scan` 的监听进程，也可以直接执行：

```bash
pkill -f "ros2 topic echo --full-length /scan"
```

## 关于 scan_data_link_check

`scan_data_link_check` 在生成结果后会继续 keep alive，方便查看节点图。工作台不会修改这个行为。

页面会在启动测试后监听 `results/data_link_timestamp`，一旦发现新报告就展示出来。报告生成后，如果不需要继续保留节点，请点击页面中的“停止测试节点”。
