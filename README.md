# ZoomIn Tool

[中文](#中文) | [English](#english)

## 中文

ZoomIn Tool 是一個 Windows 桌面手勢縮放原型工具。這個分支實驗的是「整個畫面縮放」模式：使用攝影機與 MediaPipe 手勢辨識偵測握拳與張手動作，再透過 Windows Magnification API 調整全螢幕縮放比例。

### 功能

- 啟動時自動掃描可用攝影機。
- 如果偵測到可用的外接攝影機，會優先使用外接攝影機；否則使用內建攝影機。
- 控制面板會在啟動後立即顯示即時攝影機畫面。
- 對鏡頭伸出一隻手。
- 握拳可啟動工具。
- 啟動後張開同一隻手，整個桌面畫面會開始縮放。
- 手掌靠近鏡頭時放大，遠離鏡頭時縮小。
- 當張手大小低於關閉門檻時，縮放會自動還原為 1.0x。
- 移開手或持續出現無法辨識的手勢時，也會自動還原。
- 程式結束時會強制重設 Windows 全螢幕縮放，避免系統停留在放大狀態。

### 執行方式

```powershell
.\run.ps1
```

指定攝影機：

```powershell
.\run.ps1 --camera-index 1
```

調整全螢幕縮放參數：

```powershell
.\run.ps1 --magnification-min 1.0 --magnification-max 2.0 --hand-close-threshold 0.18 --hand-full-threshold 0.90 --hand-near-threshold 1.00 --magnification-smoothing 0.16 --hand-size-step 0.05
```

測試啟動後自動進入縮放模式：

```powershell
.\run.ps1 --debug-force-zoom-ms 500
```

也可以使用：

```bat
run.bat
```

本專案預期使用名為 `zoomIn` 的 Conda 環境。若需要重建環境：

```powershell
conda env create -f environment.yml
```

### 注意事項

- Windows 相機隱私權設定必須允許桌面應用程式使用攝影機。
- 此分支使用 Windows Magnification API，因此主要支援 Windows 桌面環境。
- 控制面板可暫停、恢復偵測或結束程式。
- 執行時日誌會寫入 `logs/zoom_in_tool.log`。
- 如果握拳或張手判斷太嚴格，可調整 `src/zoom_in_tool/app.py` 內的 `AppConfig` 或使用啟動參數微調。

## English

ZoomIn Tool is a Windows desktop prototype for gesture-controlled screen zoom. This branch experiments with fullscreen zoom mode: it uses a webcam and MediaPipe hand gesture recognition to detect fist and open-palm gestures, then adjusts the Windows fullscreen magnification level through the Windows Magnification API.

### Features

- Scans available camera devices on startup.
- Prefers a readable external webcam when one is available; otherwise falls back to the built-in camera.
- Shows a live camera preview in the control panel immediately after launch.
- Detects one hand in front of the camera.
- Make a fist to arm the tool.
- Open the same hand after arming to start zooming the whole desktop.
- Move the hand closer to the camera to zoom in, and farther away to zoom out.
- Restores zoom to 1.0x when the open palm becomes smaller than the close threshold.
- Restores zoom when the hand is removed or an unrecognized gesture is held briefly.
- Forces Windows fullscreen zoom back to 1.0x when the app exits.

### Run

```powershell
.\run.ps1
```

To force a specific camera:

```powershell
.\run.ps1 --camera-index 1
```

To tune fullscreen zoom:

```powershell
.\run.ps1 --magnification-min 1.0 --magnification-max 2.0 --hand-close-threshold 0.18 --hand-full-threshold 0.90 --hand-near-threshold 1.00 --magnification-smoothing 0.16 --hand-size-step 0.05
```

To force zoom mode shortly after launch for testing:

```powershell
.\run.ps1 --debug-force-zoom-ms 500
```

Or:

```bat
run.bat
```

The project expects a Conda environment named `zoomIn`. To recreate it:

```powershell
conda env create -f environment.yml
```

### Notes

- Windows camera privacy settings must allow desktop apps to use the camera.
- This branch uses the Windows Magnification API, so it primarily targets Windows desktop environments.
- The control panel can pause/resume the detector or quit the app.
- Runtime logs are written to `logs/zoom_in_tool.log`.
- If the fist/open-palm threshold feels too strict, tune `AppConfig` in `src/zoom_in_tool/app.py` or adjust the startup arguments.
