# Patrol Robot [中文](README_zh.md) | English

This project is an inspection-robot demo implemented on the [Quectel Pi Smart Single-Board Computer](https://www.quectel.com.cn/quectel-pi/documentation-center). The robot follows a black-tape route on the floor with one camera, while a second camera watches the environment; the on-board NPU raises real-time alarms for lingering people, fire and smoke, litter, and dangerous objects. Patrol rounds can be started manually or on a schedule, and the whole system is operated from a single web console.

![](docs/assets/overview.jpg)

## Features

- Vision-based line-following chassis (no IMU required): tape tracking and smooth curves
- Fixed-camera alarm detection on the NPU: person found / person lingering, fire, smoke, garbage, dangerous objects
- Scheduled patrols: daily times or fixed interval; each round starts and stops the chassis automatically
- Unified 10 s alarm suppression: every alarm type fires at most once per 10 s
- Single web console: live annotated view, patrol control, web-configurable detection thresholds (auto-applied), event list with evidence snapshots (click to zoom)
- Three independent services talking pure HTTP: any component can be restarted without affecting the others
- Two cameras on independent data paths (USB for the road, MIPI for the environment) working simultaneously
- Fully local processing: low latency and no cloud dependency

**Supported Alarms**

> Camera placement matters: avoid strong ceiling lights in the alarm camera's view (bright lights can trigger fire false positives).

|Type|Level|Trigger|
|----------|---------|---------|
|Person found|L1|A person appears in the watch zone|
|Person lingering|L3|A person stays in view; one alarm every 10 s|
|Fire|L3|Single-frame detection, 10 s cooldown|
|Smoke|L1|Single-frame detection, 10 s cooldown|
|Garbage|L1|Bottles, cups, backpacks, etc. (COCO proxy classes)|
|Dangerous object|L3|Knives, scissors|

## Hardware Requirements

- Quectel Pi M2 single-board computer (RK3576)
- Hiwonder Raspberry Pi 5 expansion board Model A + mecanum chassis (line-following part)
- USB camera facing the floor (line following)
- MIPI camera module (IMX219) facing the environment (alarm detection)
- 20 mm black tape track: smooth closed curves, no right angles
- 5 V ≥ 3 A power adapter

## Software Environment Setup

- Operating System: Debian 13 (default OS for Quectel Pi M2)
- Python: 3.12 (bootstrapped automatically by the setup script)
- Dependencies: rknn-toolkit-lite2, numpy, opencv-python-headless, pyserial, smbus2

### Implementation Steps

1. Clone the project using git.

```bash
git clone https://github.com/Quectel-Pi/demo-patrol-robot.git
cd demo-patrol-robot
```

2. With adb access to the board, deploy the two components.

```bash
adb shell "mkdir -p /userdata/demo-line-follow /userdata/demo-static-inspection"
cd demo-line-follow && tar cf - . | adb shell "tar xf - -C /userdata/demo-line-follow" && cd ..
cd demo-static-inspection && tar cf - --exclude=records --exclude=__pycache__ . \
  | adb shell "tar xf - -C /userdata/demo-static-inspection" && cd ..
```

3. Set up the environment once (requires network on the board).

```bash
adb shell "cd /userdata/demo-static-inspection && sh scripts/setup_board.sh"
```

4. Install the three services (they also start on boot).

```bash
adb shell "cd /userdata/demo-line-follow && sh scripts_install.sh"
adb shell "cd /userdata/demo-static-inspection && sh scripts/install_system_service.sh"
```

## Project Structure

```text
demo-patrol-robot/
├── docs/
│   └── assets/                  # Documentation images
├── demo-line-follow/            # Line-following chassis
│   ├── line_follow_demo/        #   tracking engine (vendored from demo-vision-line-navigation)
│   ├── scheduler/               #   patrol scheduler: schedule config + rounds + web API
│   ├── vendor/hiwonder/         #   chassis serial SDK
│   ├── web/                     #   chassis console pages
│   ├── config/                  #   camera / motor / sensor configuration
│   └── scripts_install.sh        #   installs linefollow (8081) + patrol-scheduler (8092)
├── demo-static-inspection/      # Alarm detection
│   ├── static_inspection/       #   detection app, alarms, events, web API
│   ├── models/                  #   RK3576 RKNN models
│   ├── web/                     #   unified console (8091)
│   ├── config/                  #   camera / detection / threshold configuration
│   ├── tests/                   #   unit tests (run without an NPU)
│   └── scripts/                 #   environment setup + service install
├── README.md                    # English documentation
└── README_zh.md                 # Chinese documentation
```

## Run the program

All three services are systemd units and start automatically on boot:

|Service|Port|Function|
|----------|---------|---------|
|linefollow|8081|Line-following chassis (USB camera) and its own debug console|
|static-inspection|8091|Alarm detection (MIPI camera) and the unified web console|
|patrol-scheduler|8092|Scheduled patrol rounds, driving the chassis via HTTP|

Put the robot on the tape track, open `http://<board-ip>:8091/` in a browser, then:

1. Watch the live view: detection boxes are drawn on the environment camera.
2. Expand **巡检控制** (Patrol control) and press **开始** (Start) to run a patrol round: the chassis follows the line, and the round ends automatically after the configured duration or when the line is lost.
3. Alarms appear in the event list with evidence snapshots; click a snapshot to zoom.
4. Enable **定时** (Schedule) with daily times or an interval to run patrols automatically.

## Model Overview

Three RKNN models run in parallel on the RK3576 NPU:

- **yolo_pose.rknn** — person detection (found / lingering alarms)
- **dfire_yolov5s.rknn** — fire and smoke detection, trained on the open D-Fire dataset
- **yolov5s-640-640.rknn** — COCO 80-class object detection (garbage proxy classes and dangerous objects)

The models are licensed under Apache 2.0 and sourced from the [demo-security-equipment](https://github.com/Quectel-Pi/demo-security-equipment) and [demo-rknn-object-detect](https://github.com/Quectel-Pi/demo-rknn-object-detect) demos. The line-following engine is vendored from [demo-vision-line-navigation](https://github.com/Quectel-Pi/demo-vision-line-navigation) (Apache 2.0); see `demo-line-follow/LICENSE`.

## Reporting Issues

If you encounter any issues during use, please submit technical inquiries on the [Quectel Official Forum](https://forumschinese.quectel.com/c/quectel-pi/58). Our technical support team will respond promptly. Issues and Pull Requests are welcome to help improve this project.
