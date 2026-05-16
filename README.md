# ZoomIn Tool

[中文](#中文) | [English](#english)

## 中文

ZoomIn Tool 是一個 Windows 桌面手勢放大鏡原型工具。它使用攝影機與 MediaPipe 手勢辨識來偵測握拳與張手動作，並在游標旁顯示可動態調整大小的方形放大鏡。

### 功能

- 啟動時自動掃描可用攝影機。
- 如果偵測到可用的外接攝影機，會優先使用外接攝影機；否則使用內建攝影機。
- 控制面板會在啟動後立即顯示即時攝影機畫面。
- 對鏡頭伸出一隻手。
- 握拳可啟動工具。
- 啟動後張開同一隻手，游標旁會出現方形放大鏡。
- 放大倍率會根據張手在鏡頭中的視覺大小動態調整。
- 放大鏡區塊會跟著手掌距離放大或縮小。
- 一般張手狀態下，放大鏡預設最大為 300px；手非常靠近鏡頭時，最多可放大到 500px。
- 當張手大小低於關閉門檻時，放大鏡會自動隱藏。
- 移開手或持續出現無法辨識的手勢時，overlay 會自動隱藏。
- 支援多螢幕與不同 DPI 縮放比例，會將 Qt 邏輯座標轉換為實際螢幕像素後再擷取畫面。

### 執行方式

```powershell
.\run.ps1
```

指定攝影機：

```powershell
.\run.ps1 --camera-index 1
```

調整動態放大鏡參數：

```powershell
.\run.ps1 --lens-min-size 120 --lens-max-size 300 --lens-near-max-size 500 --magnification-min 1.1 --magnification-max 2.2 --hand-close-threshold 0.18 --hand-full-threshold 0.90 --hand-near-threshold 1.00 --lens-smoothing 0.16 --hand-size-step 0.05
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
- Overlay 是 click-through，不會阻擋滑鼠操作。
- 控制面板可暫停、恢復偵測或結束程式。
- 執行時日誌會寫入 `logs/zoom_in_tool.log`。
- 如果握拳或張手判斷太嚴格，可調整 `src/zoom_in_tool/app.py` 內的 `AppConfig` 或使用啟動參數微調。

## English

ZoomIn Tool is a Windows desktop prototype for a gesture-controlled cursor magnifier. It uses a webcam and MediaPipe hand gesture recognition to detect fist and open-palm gestures, then displays a dynamically sized square magnifier beside the cursor.

### Features

- Scans available camera devices on startup.
- Prefers a readable external webcam when one is available; otherwise falls back to the built-in camera.
- Shows a live camera preview in the control panel immediately after launch.
- Detects one hand in front of the camera.
- Make a fist to arm the tool.
- Open the same hand after arming to show a square magnifier beside the cursor.
- Adjusts lens magnification based on the apparent open-palm size in the camera.
- Grows and shrinks the lens display based on the apparent hand distance.
- The normal open-palm lens tops out at 300px by default, then can grow toward 500px when the hand is very close to the camera.
- Hides the lens automatically when the open palm becomes smaller than the close threshold.
- Hides the overlay when the hand is removed or an unrecognized gesture is held briefly.
- Handles multi-monitor DPI scaling by mapping Qt logical cursor coordinates to native screen pixels before capture.

### Run

```powershell
.\run.ps1
```

To force a specific camera:

```powershell
.\run.ps1 --camera-index 1
```

To tune the dynamic lens:

```powershell
.\run.ps1 --lens-min-size 120 --lens-max-size 300 --lens-near-max-size 500 --magnification-min 1.1 --magnification-max 2.2 --hand-close-threshold 0.18 --hand-full-threshold 0.90 --hand-near-threshold 1.00 --lens-smoothing 0.16 --hand-size-step 0.05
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
- The overlay is click-through, so it should not block mouse input.
- The control panel can pause/resume the detector or quit the app.
- Runtime logs are written to `logs/zoom_in_tool.log`.
- If the fist/open-palm threshold feels too strict, tune `AppConfig` in `src/zoom_in_tool/app.py` or adjust the startup arguments.
