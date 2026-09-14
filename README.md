# EMG + MediaPipe 同步資料集錄製

`record_dataset.py` 會在同一個程序中啟動 BLE EMG 板與相機，使用 MediaPipe
產生 `OPEN` / `FIST` ground truth。錄製開始後的前 10 秒，請做**一次明顯、快速、
左右來回的用力揮手**，之後短暫靜止，再開始反覆張手與握拳。

EMG 連線後會先進行預設 10 秒的靜止校正，這段期間不會寫入錄製資料，也不要
揮手。校正完成並顯示 `Recording started` 後，才開始計算上述 10 秒同步區間。
可用 `--calibration-seconds` 調整校正時間。

程式會分別從兩種訊號找同步 pattern：

- `emg_wave_detector.py`：對每個 EMG channel 去趨勢、算 80 ms RMS envelope，
  用 robust z-score 找最強的肌肉活動 burst。
- `camera_wave_detector.py`：優先用 MediaPipe 掌心座標的速度、移動距離、移動範圍與
  方向反轉找揮手；快速甩動造成 motion blur 時，會改用「揮動前看得到手、短暫失去
  tracking、揮動後重新看見手」的 visibility-dropout pattern。

同步時會先找相機揮手，再於同一時間附近尋找 EMG burst；不再讓錄製起點的電極瞬變
被誤認成同步動作。兩邊偵測到的結束時間若相差超過 0.75 秒，仍會判定同步失敗。

兩邊都以「揮手結束 + 0.2 秒 settle time」設為 `t=0`，所以揮手以及揮手前的
資料都不會進入訓練集。這比用兩個程式的啟動時間對齊更能抵抗 BLE、相機 buffer
和 MediaPipe 非同步推論延遲。

## 安裝與錄製

整個專案統一使用根目錄的 `.venv`；它同時包含 BLE、MediaPipe、資料處理與
`exg_program` 即時繪圖程式所需的依賴：

```bash
cd ~/proj/EMG_receiver
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python record_dataset.py --duration 60
```

`--duration 0`（預設）代表按 `q`、`Esc` 或關閉視窗才停止。常用參數：

```bash
python record_dataset.py \
  --device-name EXG_34DA4082 \
  --camera /dev/video0 \
  --session-id subject01_trial01 \
  --duration 60 \
  --mirror
```

未使用 `--no-display` 時會同時開啟相機與即時 EMG 波形視窗。波形只為顯示而移除
DC offset，CSV 仍保存原始 CH1；視窗會標記校正開始/結束、同步區間、相機偵測到的
揮手起訖，以及每次有效的 `OPEN` / `FIST` 變換。相機同步 marker 直接疊在 EMG
時間軸上，可用來目視確認動作與肌電 activity 是否落在同一時段。

建議每個 session 做數次 `OPEN -> FIST -> OPEN`，每個姿勢至少維持約 1 秒；
兩次轉換之間不要持續揮動手臂。MediaPipe 無法確定的過渡畫面會保留為 `OTHER`，
但不會拿去訓練當前狀態分類器。

## 每次錄製的輸出

預設輸出在 `data/session_YYYYMMDD_HHMMSS/`：

- `raw_emg.csv`：原始 250 Hz、四 channel EMG 與板端 sample counter。
- `raw_camera.csv`：MediaPipe 非同步結果、手勢信心、掌心位置與 21 個 `x/y/z`
  landmarks。即使同步失敗，這兩個 raw 檔仍會留下來供重新處理。
- `aligned_samples.csv`：以同步點歸零的 250 Hz EMG，每列附最近 MediaPipe 標籤、
  camera 時間與 time difference。`label_id`: `OPEN=0`、`FIST=1`、無效標籤 `-1`。
- `state_windows.npz`：當前手勢模型資料。`X` shape 預設為
  `[windows, 50 samples, 4 channels]`（200 ms），`y`: `OPEN=0`、`FIST=1`。
- `intent_windows.npz`：動作前兆/RNN 資料。`X` shape 預設為
  `[windows, 250 samples, 4 channels]`（1 秒 history），`y`:
  `NONE=0`、`OPEN_SOON=1`、`FIST_SOON=2`。正樣本代表 0.08–0.50 秒內會進入
  目標姿勢，並另外保存 `time_to_transition_s`。
- `capture.json`：硬體與 raw capture 摘要；`synchronization.status`、`succeeded`、
  `error` 與 `summary` 會明確記錄同步是否成功及失敗原因。
- `metadata.json`：同步事件、裁切時間、window 參數、標籤 mapping 與偵測到的轉換。

NPZ 可直接載入：

```python
import numpy as np

data = np.load("data/subject01_trial01/state_windows.npz")
X = data["X"]  # float32: [N, time, channel]
y = data["y"]  # int64
```

`X` 刻意保存 raw EMG。濾波器與 normalization 只能用 training subjects/session
估計後再套到 validation/test，否則會 data leakage。資料切分也應以受試者（最佳）
或完整 session 為單位，不能隨機拆 individual windows。

目前使用單一 EMG input；可在 `emg_capture.py` 用
`EMG_INPUT_1_HAS_VALUE`～`EMG_INPUT_4_HAS_VALUE` 設定四個實體輸入。未啟用的
input 仍保留 `CH1`～`CH4` 欄位與相同 NPZ shape，但所有樣本會寫成 `0.0`。

## 離線檢查與重新同步

可先單獨查看兩個 detector 找到的時間：

```bash
python emg_wave_detector.py data/subject01_trial01/raw_emg.csv
python camera_wave_detector.py data/subject01_trial01/raw_camera.csv
```

若 detector 太嚴格，可降低 EMG robust z-score 或 camera normalized speed，輸出到
新的資料夾（不覆蓋舊檔）：

```bash
python dataset_builder.py \
  --emg-csv data/subject01_trial01/raw_emg.csv \
  --camera-csv data/subject01_trial01/raw_camera.csv \
  --output data/subject01_trial01_retry \
  --session-id subject01_trial01 \
  --emg-wave-z 5.5 \
  --camera-wave-speed 0.40
```

## 兩種模型的建議起點

目前狀態分類先用 `state_windows.npz` 做 baseline：每 channel 取 RMS、MAV、waveform
length、zero crossings，再試 logistic regression / random forest。它容易除錯，也能先
驗證電極位置是否真的把 OPEN/FIST 分開；之後再比較 1D CNN。

提前預測使用 `intent_windows.npz`。建議先做 GRU 或 temporal 1D CNN，輸出三分類
`NONE / OPEN_SOON / FIST_SOON`。評估時除了 F1，還要報「在 MediaPipe transition
之前幾毫秒首次穩定觸發」與 false alarms/minute。預設 0.08–0.50 秒的 prediction
horizon 是起點，應依實際 EMG 相對動作的 lead-time 分布再調整。
