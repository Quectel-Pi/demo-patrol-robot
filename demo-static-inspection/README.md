# 静态巡检相机 Static Inspection

[中文](README.md) | [English](#english)

固定相机的静态巡检 demo（Quectel Pi M2 / RK3576）：不依赖任何底盘/循迹组件，
相机固定架设，NPU 实时监测画面内 **人员逗留、火焰/烟雾、垃圾/杂物、危险物品**，
事件抓拍存证 + Web 控制台。

> 独立项目（branch `static-inspection`），与巡检机器人 demo（master）无关。

## 功能

| 检测项 | 模型 | 判定 |
|---|---|---|
| 人员逗留 | `yolo_pose.rknn`（NPU核0） | 布防区域内持续 ≥10s 告警（IoU 跟踪，冷却 60s） |
| 火焰 | `dfire_yolov5s.rknn`（D-Fire，NPU核1） | 连续 3 帧确认 + 静态过滤抗误报，L3 |
| 烟雾 | 同上 | 30 帧滑窗命中 10 次才报警（抗反光误报），L1 |
| 垃圾/杂物 | `yolov5s-640-640.rknn`（COCO） | bottle/cup/backpack 等连续 3 帧确认（专用模型可插拔） |
| 危险物品 | 同上 | knife/scissors 连续 2 帧确认，L3 |

## Web 控制台（8091）

- 实时标注画面（检测框 + 状态条）
- **布防区域画布框选**：在画面上点选多边形，逗留判定只对区域内生效（空=全画面）
- 检测启停开关、事件列表（时间/级别/详情/抓拍缩略图）
- 中英切换

## 部署（板端联网后）

```bash
git clone <本仓库> && cd demo-static-inspection     # 或 adb 推送: scripts/deploy_from_dev.sh
sh scripts/setup_board.sh                           # /opt/py312 + rknnlite (幂等)
sh scripts/install_system_service.sh                # systemd 常驻 (与 patrol-* 服务互斥, 自动停用对方)
# 浏览器打开 http://<板子IP>:8091/
```

注意：`install_system_service.sh` 会自动停用巡检机器人的 patrol-linebot / patrol-inspector
服务（摄像头独占，二者不能同时跑）。切回巡检机器人：
`systemctl disable --now static-inspection && systemctl enable --now patrol-linebot patrol-inspector`

## 配置 `config/inspection.json`

- `camera.device`：留空自动找 USB 摄像头（推荐）；分辨率默认 1280x720
- `detection.dwell.zone`：归一化多边形（空=全画面）；网页上框选会写回此文件
- `detection.garbage_model`：专用垃圾模型插拔（model 路径 + names + layout），无需改代码
- `web.port`：默认 8091

## 目录结构

```text
demo-static-inspection/
├── config/inspection.json      # 统一配置
├── models/                     # 3 个 RK3576 RKNN 模型 + COCO 标签
├── static_inspection/           # 应用
│   ├── app.py                   # 采集→检测→事件→标注→Web 主循环
│   ├── capture.py               # USB 摄像头自动定位 (MJPG, 失活探测)
│   ├── vision/rknn_runtime.py   # 通用 rknn/onnx 推理 (v5/v8/pose)
│   ├── dwell.py / fire_alarm.py / garbage.py   # 判定逻辑
│   ├── events.py                # events.jsonl + 抓拍
│   └── webapp.py                # 控制台 (8091)
├── web/index.html               # 前端 (含布防区域画布编辑)
├── scripts/                     # setup / deploy / install service
└── tests/                       # 纯逻辑测试 (x86 可跑)
```

## 输出

- `records/events.jsonl`：事件流（type/level/message/bbox/score/snapshot）
- `records/snaps/`：每事件原始帧抓拍
- Web API：`/api/status` `/api/events` `/api/zone` `/snapshot.jpg` `/stream.mjpg` `/snap/<name>`

## License

Apache-2.0（检测框架源自 demo-security-equipment / demo-rknn-object-detect，Apache-2.0）

---

<a name="english"></a>
# Static Inspection (English)

Fixed-camera inspection demo on Quectel Pi M2 (RK3576). No chassis dependency.
The NPU monitors the scene for **person lingering, fire/smoke, garbage and dangerous
objects**, with evidence snapshots and a bilingual web console (port 8091) that
includes a canvas zone editor. Deploy with `scripts/setup_board.sh` +
`scripts/install_system_service.sh` (mutually exclusive with the patrol-robot
services — the installer disables them automatically). Configuration in
`config/inspection.json`; a dedicated garbage model can be plugged in via
`detection.garbage_model` without code changes.
