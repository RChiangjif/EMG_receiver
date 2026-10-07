# EMG Receiver

本專案把 EXG BLE 接收、裝置／主機 time sync、即時波形、錄製、鏡頭與模型整合成
一個只監聽 `127.0.0.1` 的網站。核心永遠只有一條 BLE 連線；鏡頭、MediaPipe 手勢、
MediaPipe 起立／坐下、EXG paper/stone 與後續功能以 Python 外掛按需啟停。

## 安裝

建議使用原生 Python 3.11；程式也支援現有的 Python 3.10 環境。

```bash
python3 -m venv .venv
source .venv/bin/activate
make install
```

MediaPipe 及 OpenCV 只在對應外掛啟用時 import。Apple Silicon 請使用 arm64 Python，
不要透過 Rosetta 建立虛擬環境。

`emg_receiver.yaml` 是每台電腦各自保存的 runtime 設定，不納入 Git。檔案不存在時，
程式會依平台選擇相機來源（macOS 只接受 FaceTime／內建相機，WSL2 使用 `/dev/video0`），並將 sessions
放在 repo 的 `sessions/`。需要預先自訂時，可複製 `emg_receiver.example.yaml` 為
`emg_receiver.yaml`；範例刻意不指定相機來源與絕對路徑。

## 開發啟動

WSL2 開發時，每個開發工作階段只需執行一次：

```bash
make dev
```

這個指令會先尋找並 attach 設定的 Bluetooth／Camera USB 裝置，再由 WSL 原生
Python 啟動網站。裝置尚未 shared 時才會跳出 Windows UAC；已 shared 的裝置不要求
管理員權限。Docker 不參與網站、BLE 或相機執行。

啟動後修改 `src/emg_receiver/` 內的 Python、HTML、CSS、JavaScript 或 YAML，server
會自動重啟，既有頁面也會在新 process 就緒時自行重新載入，不必再次執行 `make`。
USB attach 只在最初執行 `make dev` 時發生，不會在每次 reload 重跑。

> 開發 reload 會正常關閉舊 process；若當時正在錄製，該 session 會以 interrupted
> 完成收尾。需要不中斷的實機錄製時，請勿同時修改原始碼。

網站會依廣播名稱 `EXG_34DA4082` 自動連接 EXG，不顯示 USB 清單。Webcam 是選用
裝置，未接上時仍會啟動核心服務；WSL2 預設來源為 `/dev/video0`。

## 穩定啟動

macOS：

```bash
make run
```

第一次使用時，macOS 會詢問 Bluetooth 與 Camera 權限；若曾拒絕，請至
`System Settings → Privacy & Security → Bluetooth / Camera` 開啟終端機或 Python
啟動器的權限。

WSL2 若不需要監看檔案，先 attach 裝置再啟動穩定模式：

```bash
make attach-usb
make run
```

瀏覽器入口為 <http://127.0.0.1:8765>。也可直接執行：

```bash
PYTHONPATH=src .venv/bin/python -m emg_receiver.cli serve \
  --open --port 8765 --config emg_receiver.yaml
```

CH1–CH4 可直接在波形上方勾選；四個圖位固定保留，未勾選的通道留空且不寫入
後續 session CSV。錄影期間通道選擇會鎖定。`emg_receiver.yaml` 在網站更新設定時
原子寫入；改變 camera source 後需重新啟動 server。

右側 `02 MODULES` 的 `DISPLAY BANDPASS` 可即時調整顯示波形的 low/high cut；設定會
保存到 `emg_receiver.yaml`，但不改動原始錄製資料或 EMG 模型輸入。

即時頁面使用兩條彼此獨立的資料路徑：`/api/v1/events` 只傳 JSON 控制狀態、
MediaPipe 與其他 module 結果；`/api/v1/waveform` 只傳每個新到 EXG／ACC batch 的
binary incremental frame，不重送整段歷史。瀏覽器以固定五秒 TypedArray ring buffer
保存預覽，前景頁面用 `requestAnimationFrame` 目標 60 FPS 重畫。60 FPS 是畫面更新率，
不會把 sensor batch 拆分、複製或限速成 60 個封包。

所有顯示時間軸都以來源資料的 Unix `timestamp_ns` 對齊到同一個五秒 live window。
相機 MJPEG 預覽仍使用容量一的最新影格佇列，不等待 EXG 或模型結果；模型較慢時只會
讓該模型的時間線落後，不會延遲相機畫面。

錄製由 server 在 receiver 收到 raw batch 時直接寫入 SessionManager，不經過任何
瀏覽器 WebSocket。瀏覽器未連線、切到背景、處理太慢或重新連線時，預覽可以丟棄
過期畫面 batch，但不會阻塞或遺失 server 端錄製資料。

## Session Review

在另一台 Apple Silicon Mac 上複製此私人 repo，即可取得目前的四個示範 sessions 與
`demo_model/artifacts/` 模型。使用原生 arm64 Python 3.11，從 repo 根目錄執行：

```bash
git clone https://github.com/RChiangjif/EMG_receiver.git
cd EMG_receiver
python3.11 -m venv .venv
source .venv/bin/activate
make install
PYTHONPATH=src .venv/bin/python -m emg_receiver.cli serve --open --no-auto-connect
```

`--no-auto-connect` 可在沒有 EXG 裝置時先展示 Session Review；要展示 Live BLE
功能，接上裝置後改用 `make run`。新 Mac 會使用自己的 `sessions/` 路徑與 camera
預設來源 0，不需複製本機的 `emg_receiver.yaml`。錄製資料包含 EXG 與鏡頭影像，
只應分享給有權存取此私人 repo 的人。四個 demo session 都附有 H.264 播放檔；
若要比照目前的 Live 設定，請在頁面選取 CH1–CH4，並將顯示 bandpass 設為
5–40 Hz，再啟用需要的 modules。

同一個 `/` 頁面上方提供 `LIVE` 與 `SESSION REVIEW` 兩個 tab。切換 tab 不會重新
載入頁面，也不會停止 BLE、背景錄製、Live modules 或 websocket。Review 只列出已有
camera MP4 的 `completed`／`interrupted` session，保留實際目錄名稱（包括人工加上的
`(walking)`）；第一次開啟會選最新 session 並 muted autoplay，離開時暫停，返回時保留
session 與播放位置。

Review 的進度條與 ±5 秒控制使用 `frames.csv` 的真實 `timestamp_ns`，不是假設固定
video FPS；seek 會先找最近 camera frame，再換算 MP4 media time。CH1–CH4 會套用該
session 保存的 display bandpass 設定，ACC 因未錄製所以不顯示。Camera、EXG、保存的
MediaPipe landmarks、135° Body State、既有 module CSV 與模型結果都以同一 playhead
顯示在 `-2.5～+2.5 s`。

`02 MODULES` 也會列出 `demo_model/artifacts/runs/*/models/*/model.npz` 中 checksum 驗證成功的
registry artifacts。model ID 為 `<run-id>--<architecture>`，所以 0.5 秒與 1.0 秒的
logistic／MLP／CNN 各版本模型可分別 ENABLE／DISABLE，也能同時執行。Live 模型結果走
既有 EXG stream，Review 第一次要求某個 session/model 組合時做 offline replay，之後
在 server 與 browser 都使用快取；這些 model modules 不參與錄製，也不寫 session CSV。
Review replay 使用曾參與訓練的現有 sessions，因此是 final-model visualization，不是
held-out evaluation。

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

## 程式碼範圍

目前維護、執行與測試的應用程式只有 `src/emg_receiver/`。舊 EXG 程式與韌體原始碼
集中在 [`reference/`](reference/README.md)，只供查閱既有協定與裝置行為；它們不是
安裝、runtime、測試或建置輸入，本專案也不提供韌體建置流程。

## 操作模型

- BLE 會依 `device_name` 自動尋找 `EXG_34DA4082`，也可從 API 掃描後指定裝置。
- 收到相容資料並完成 10 秒 waveform warm-up 後即可 Start；SY01/SR01 成功時
  使用低 RTT clock fit，未收到回覆時則以每個封包的 sensor tick／抵達時間建立
  fallback，不會中斷 BLE 或阻擋錄製。
- 錄製開始後，外掛開關與錄製設定會鎖定到 Stop 完成。
- `mediapipe_gesture` 與 `mediapipe_body_state` 都會自動啟用其 `camera` 依賴。
- `mediapipe_body_state` 使用左右膝關節的平均角度判斷 `SITTING`／`STANDING`：
  `<135°` 為 `SITTING`，`>=135°` 為 `STANDING`。
- 多個偵測模型可以同時執行；某個選配外掛失敗不會停止 EXG 核心錄製。
- Sit-to-stand registry model 使用 artifact 自帶的 0.5／1.0 秒 window、threshold 與
  一秒 cooldown；timeline 的 probability 位於實際推論時間，trigger marker 位於
  `t+100 ms`。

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

`make dev` 會在新增或修改原始碼後自動重啟 server；已探索的外掛可在網站即時啟停。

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
    ├── mediapipe_body_state/
    │   ├── predictions.csv
    │   └── summary.json
    └── <plugin-id>/predictions.csv
```

EXG CSV 的 `timestamp_ns` 由 sensor tick、SY01/SR01 fit 與 host epoch anchor 產生；
camera frames 與模型結果也使用 Unix nanosecond，可直接對齊。協定細節見
[`docs/PROTOCOL.md`](docs/PROTOCOL.md)。Camera 的 `timing.json` 會保留要求值與
實際 negotiated resolution／FPS／codec；`predictions_20hz.csv` 是舊分析流程可用的
固定 20 Hz nearest-observation 相容輸出。

Body State 的 `predictions.csv` 保存 `frame_id`、`timestamp_ns`，以及 MediaPipe
index 0–32 的完整 normalized pose 與 world pose raw data。每個 landmark 的 `x`、
`y`、`z`、`visibility`、`presence` 都是獨立 CSV 欄位（例如 `pose_0_x`、
`world_32_presence`），不是 JSON；狀態、膝角與其他衍生 feature 不寫入 CSV，供後續
data preprocessing 自行計算。`summary.json` 的 `sit_to_stand_count` 記錄錄製範圍內
`SITTING` 轉為 `STANDING` 的次數，方便快速估計該筆資料量。

## 驗證

```bash
make test
```

實機發佈前依 [`docs/hardware-smoke-test.md`](docs/hardware-smoke-test.md) 分別在
WSL2 與 Mac M1 執行一次。
