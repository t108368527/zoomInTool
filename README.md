# ZoomIn Tool

Windows desktop prototype for a gesture-controlled cursor magnifier.

## Behavior

- The app scans available camera indices on startup.
- If a readable external camera is found, it is selected before the built-in camera.
- The control panel shows the live camera preview immediately.
- Show one hand to the camera.
- Make a fist to arm the tool.
- Open the same hand after arming. A square magnifier appears beside the cursor.
- The lens magnification changes with the apparent open-palm size in the camera.
- The lens display grows and shrinks with the apparent open-palm size in the camera.
- The normal open-palm lens tops out at 300px by default, then can grow toward 500px when the hand is very close to the camera.
- If the open palm becomes smaller than the close threshold, the lens hides automatically.
- Remove the hand or hold an unrecognized gesture briefly to hide the overlay.
- Multi-monitor DPI scaling is handled by mapping Qt logical cursor coordinates to native screen pixels before capture.

## Run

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

## Notes

- Windows camera privacy settings must allow desktop apps to use the camera.
- The overlay is click-through, so it should not block mouse input.
- The control panel can pause/resume the detector or quit the app.
- Runtime logs are written to `logs/zoom_in_tool.log`.
- If the fist/open-palm threshold feels too strict, tune `AppConfig` in `src/zoom_in_tool/app.py`.
