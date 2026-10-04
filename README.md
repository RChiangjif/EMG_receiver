# EMG Receiver

本專案把 EXG BLE 接收、裝置／主機 time sync、即時波形、錄製、鏡頭與模型整合成
一個只監聽 `127.0.0.1` 的網站。核心永遠只有一條 BLE 連線；鏡頭、MediaPipe 手勢、
EXG paper/stone 與後續功能以 Python 外掛按需啟停。

## 安裝

建議使用原生 Python 3.11；程式也支援現有的 Python 3.10 環境。

```bash
python3 -m venv .venv
source .venv/bin/activate
make install
```

MediaPipe 及 OpenCV 只在對應外掛啟用時 import。Apple Silicon 請使用 arm64 Python，
不要透過 Rosetta 建立虛擬環境。

## 啟動

macOS：

```bash
make run
```

第一次使用時，macOS 會詢問 Bluetooth 與 Camera 權限；若曾拒絕，請至
`System Settings → Privacy & Security → Bluetooth / Camera` 開啟終端機或 Python
啟動器的權限。

WSL2：

```bash
make run-wsl
```

這個指令會自動尋找設定的 Bluetooth／Camera USB 裝置。裝置尚未 shared 時才會
跳出 Windows UAC，確認後自動 bind、attach 並啟動網站；已 shared 的裝置不要求
管理員權限。網站啟動後會依廣播名稱 `EXG_34DA4082` 自動連接 EXG，不顯示 USB
清單。Webcam 是選用裝置，未接上時仍會啟動核心服務；預設來源為 `/dev/video0`。

瀏覽器入口為 <http://127.0.0.1:8765>。也可直接執行：

```bash
PYTHONPATH=src .venv/bin/python -m emg_receiver.cli serve \
  --open --port 8765 --config emg_receiver.yaml
```

CH1–CH4 可直接在波形上方勾選；四個圖位固定保留，未勾選的通道留空且不寫入
後續 session CSV。錄影期間通道選擇會鎖定。`emg_receiver.yaml` 在網站更新設定時
原子寫入；改變 camera source 後需重新啟動 server。

## 診斷與重新訓練

不啟動網站也能擷取 TS01／SY01／SR01、tick rate、sample rate 與原始 JSONL：

```bash
PYTHONPATH=src .venv/bin/python -m emg_receiver.cli diagnose-time-sync \
  --output time-sync-capture.jsonl
```

它預設自動尋找 `EXG_34DA4082`；只有需要覆寫時才使用 `--device-name` 或
`--address`。WSL 可加 `--windows-clock` 比較 Windows QPC，或用
`--set-device-time` 傳送既有的裝置校時命令。

舊 paper／stone 錄製已整理到 `training_data/hand_state/`，可重新訓練：

```bash
PYTHONPATH=src .venv/bin/python -m emg_receiver.cli train-hand-state \
  --output hand_state_model.npz
```

若要讓網站使用新模型，把輸出檔複製到
`src/emg_receiver/plugins/builtin/emg_hand_state/assets/hand_state_model.npz`，
確認測試後再取代現有模型。

## 操作模型

- BLE 會依 `device_name` 自動尋找 `EXG_34DA4082`，也可從 API 掃描後指定裝置。
- time-sync 與 10 秒 waveform warm-up 完成後才允許 Start。
- 錄製開始後，外掛開關與錄製設定會鎖定到 Stop 完成。
- `mediapipe_gesture` 會自動啟用其 `camera` 依賴。
- 多個偵測模型可以同時執行；某個選配外掛失敗不會停止 EXG 核心錄製。

## 新增外掛

在 `src/emg_receiver/plugins/builtin/<plugin-id>/` 加入：

```text
manifest.yaml
plugin.py
```

manifest 宣告 dependencies、consumes、produces、recording 與設定 schema；
`plugin.py` 提供 `create_plugin()`，回傳實作以下 async lifecycle 的物件：

```python
start(context)
stop()
on_session_start(session)
on_session_stop(session)
```

新增原始碼後需重啟 server；已探索的外掛可在網站即時啟停。

## 錄製資料

新錄製使用 schema v1：

```text
sessions/<session-id>/
├── session.json
├── events.ndjson
├── exg/
│   ├── samples.csv
│   └── time_sync.json
├── camera/
│   ├── video.mp4
│   ├── frames.csv
│   └── timing.json
└── plugins/
    ├── mediapipe_gesture/
    │   ├── predictions.csv
    │   └── predictions_20hz.csv
    └── <plugin-id>/predictions.csv
```

EXG CSV 的 `timestamp_ns` 由 sensor tick、SY01/SR01 fit 與 host epoch anchor 產生；
camera frames 與模型結果也使用 Unix nanosecond，可直接對齊。協定細節見
[`docs/PROTOCOL.md`](docs/PROTOCOL.md)。Camera 的 `timing.json` 會保留要求值與
實際 negotiated resolution／FPS／codec；`predictions_20hz.csv` 是舊分析流程可用的
固定 20 Hz nearest-observation 相容輸出。

## 驗證

```bash
make test
```

實機發佈前依 [`docs/hardware-smoke-test.md`](docs/hardware-smoke-test.md) 分別在
WSL2 與 Mac M1 執行一次。
