FROM ros:humble-ros-base

SHELL ["/bin/bash", "-c"]
ENV DEBIAN_FRONTEND=noninteractive
ENV ROS_LOCALHOST_ONLY=0
ENV FASTDDS_BUILTIN_TRANSPORTS=UDPv4

WORKDIR /workspace

RUN apt-get update && apt-get install -y --no-install-recommends \
    python3-colcon-common-extensions \
    python3-pip \
    ros-humble-sensor-msgs \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /tmp/requirements.txt
RUN pip3 install --no-cache-dir -r /tmp/requirements.txt

COPY . .

RUN source /opt/ros/humble/setup.bash \
    && colcon build --symlink-install

EXPOSE 8765

CMD ["bash", "-lc", "source /opt/ros/humble/setup.bash && source /workspace/install/setup.bash && python3 lidar_eval_workbench/app.py --host 0.0.0.0 --port 8765"]
