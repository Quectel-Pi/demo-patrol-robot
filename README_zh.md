# 巡检机器人 [English](README.md) | 中文

本项目是基于[移远 Quectel Pi 智能单板计算机](https://www.quectel.com.cn/quectel-pi/documentation-center)实现的巡检机器人 demo。机器人通过一颗朝下的摄像头沿地面黑线轨迹行驶，另一颗摄像头监控环境，板载 NPU 实时产生人员逗留、火焰烟雾、垃圾杂物、危险物品等告警；巡检回合可手动触发或按排程自动执行，全部功能在统一的 Web 控制台操作。

![](docs/assets/overview.jpg)

## 功能特性

- 纯视觉循迹底盘（无需 IMU）：黑胶带循线、平滑弯道
- 固定相机 NPU 告警检测：人员出现 / 人员逗留、明火、烟雾、垃圾、危险物品
- 定时巡检：每日定点时刻或固定间隔，到点自动启动循迹、超时自动结束
- 统一的 10 秒告警抑制：每类告警每 10 秒最多一条
- 单一 Web 控制台：实时标注画面、巡检控制、检测阈值网页配置（自动生效）、事件列表带证据抓拍（点击放大）
- 三个独立服务纯 HTTP 通信：任一组件重启不影响其余组件
- 双摄像头独立数据通道（USB 拍路面、MIPI 拍环境），可同时工作
- 全本地处理：低时延、不依赖云端

**支持的告警**

> 相机安装位置需要注意：告警摄像头画面内避免强光源直射（吸顶灯等强光可能触发火焰误报）。

|告警类型|级别|触发条件|
|----------|---------|---------|
|发现人员|L1|布防区域内出现人员|
|人员逗留|L3|人员持续在场，每 10 秒一条|
|明火|L3|单帧检出，10 秒冷却|
|烟雾|L1|单帧检出，10 秒冷却|
|垃圾/杂物|L1|瓶子、杯子、背包等（COCO 代理类别）|
|危险物品|L3|刀、剪刀|

## 硬件要求

- Quectel Pi M2 单板计算机（RK3576）
- Hiwonder 树莓派 5 扩展板 Model A + 麦轮底盘（循迹部分）
- 朝下安装的 USB 摄像头（循迹）
- 朝向环境的 MIPI 摄像头模组（IMX219，告警检测）
- 20mm 黑胶带轨道：平滑闭合曲线，不含直角
- 5V ≥ 3A 电源适配器

## 软件环境搭建

- 操作系统：Debian 13（Quectel Pi M2 默认系统）
- Python：3.12（由部署脚本自动安装）
- 依赖：rknn-toolkit-lite2、numpy、opencv-python-headless、pyserial、smbus2

### 实施步骤

1. 使用 git 克隆项目。

```bash
git clone https://github.com/Quectel-Pi/demo-patrol-robot.git
cd demo-patrol-robot
```

2. 在可 adb 连接板子的电脑上，部署两个组件。

```bash
adb shell "mkdir -p /userdata/demo-line-follow /userdata/demo-static-inspection"
cd demo-line-follow && tar cf - . | adb shell "tar xf - -C /userdata/demo-line-follow" && cd ..
cd demo-static-inspection && tar cf - --exclude=records --exclude=__pycache__ . \
  | adb shell "tar xf - -C /userdata/demo-static-inspection" && cd ..
```

3. 板端联网后执行一次环境安装。

```bash
adb shell "cd /userdata/demo-static-inspection && sh scripts/setup_board.sh"
```

4. 安装三个服务（开机自启）。

```bash
adb shell "cd /userdata/demo-line-follow && sh scripts_install.sh"
adb shell "cd /userdata/demo-static-inspection && sh scripts/install_system_service.sh"
```

## 项目结构

```text
demo-patrol-robot/
├── docs/
│   └── assets/                  # 文档图片
├── demo-line-follow/            # 循迹底盘
│   ├── line_follow_demo/        #   循迹引擎（源自 demo-vision-line-navigation）
│   ├── scheduler/               #   巡检调度器：排程配置 + 回合控制 + Web API
│   ├── vendor/hiwonder/         #   底盘串口 SDK
│   ├── web/                     #   底盘控制台页面
│   ├── config/                  #   相机 / 电机 / 传感器配置
│   └── scripts_install.sh       #   安装 linefollow (8081) + patrol-scheduler (8092)
├── demo-static-inspection/      # 告警检测
│   ├── static_inspection/       #   检测应用、告警逻辑、事件存储、Web API
│   ├── models/                  #   RK3576 RKNN 模型
│   ├── web/                     #   统一控制台（8091）
│   ├── config/                  #   相机 / 检测 / 阈值配置
│   ├── tests/                   #   单元测试（无 NPU 可运行）
│   └── scripts/                 #   环境安装 + 服务安装
├── README.md                    # 英文文档
└── README_zh.md                 # 中文文档
```

## 运行程序

三个服务均为 systemd 服务，开机自动启动：

|服务|端口|功能|
|----------|---------|---------|
|linefollow|8081|循迹底盘（USB 摄像头）及其调试控制台|
|static-inspection|8091|告警检测（MIPI 摄像头）与统一 Web 控制台|
|patrol-scheduler|8092|定时巡检调度，通过 HTTP 驱动底盘|

将机器人放到黑线轨道上，浏览器打开 `http://<板子IP>:8091/`：

1. 实时画面：环境摄像头的检测框直接叠加显示。
2. 展开「巡检控制」，点「开始」执行一轮巡检：底盘沿线行驶，到达设定时长或丢线后自动结束。
3. 告警实时进入事件列表并附带证据抓拍，点击抓拍可放大查看。
4. 勾选「定时」并设置每日时刻或间隔，即可自动巡检。

## 模型说明

三个 RKNN 模型在 RK3576 NPU 上并行运行：

- **yolo_pose.rknn** —— 人体检测（发现 / 逗留告警）
- **dfire_yolov5s.rknn** —— 火焰 / 烟雾检测，基于开源 D-Fire 数据集训练
- **yolov5s-640-640.rknn** —— COCO 80 类目标检测（垃圾代理类别与危险物品）

模型均以 Apache 2.0 许可发布，来自 [demo-security-equipment](https://github.com/Quectel-Pi/demo-security-equipment) 与 [demo-rknn-object-detect](https://github.com/Quectel-Pi/demo-rknn-object-detect) demo。循迹引擎源自 [demo-vision-line-navigation](https://github.com/Quectel-Pi/demo-vision-line-navigation)（Apache 2.0），见 `demo-line-follow/LICENSE`。

## 问题反馈

使用过程中如遇问题，请在[移远官方论坛](https://forumschinese.quectel.com/c/quectel-pi/58)提交技术咨询，我们的技术支持团队会及时回复。欢迎提交 Issue 与 Pull Request 帮助完善本项目。
