# MediaPipe 即時手勢辨識

用攝影機即時辨識一隻手，並顯示 21 個手部關節點、骨架、左右手、信心分數、手勢與 FPS。若有需要，仍可用 `--max-hands` 調高數量；CSV 目前取辨識結果中的第一隻手。

程式使用 MediaPipe `LIVE_STREAM` 非同步輸入。相機畫面不必等待每次推論完成；MediaPipe 忙碌時允許丟棄輸入幀，避免排隊造成延遲持續累積。

手勢會顯示在每隻手的標籤上：

- `OPEN`：MediaPipe 內建的 `Open_Palm`
- `FIST`：MediaPipe 內建的 `Closed_Fist`
- `OTHER`：過渡姿勢或其他手勢

程式直接使用 MediaPipe `GestureRecognizer` 與官方 `gesture_recognizer.task` 模型，並將分類範圍限制為 `Closed_Fist` 與 `Open_Palm`。畫面同時會顯示辨識信心分數，以及兩個不同的效能數字：

- `View`：相機讀取與畫面更新 FPS，預設低於 20 時會變紅。
- `MP`：MediaPipe 實際完成辨識結果的 FPS。

這兩個數字分開顯示，才能判斷瓶頸是在鏡頭或 MediaPipe，而不會把非同步處理誤認成推論效能。

檔案依責任分開：

- `hand_tracking.py`：鏡頭設定、FPS 顯示與應用程式主迴圈。
- `mediapipe_recognizer.py`：MediaPipe 模型、非同步輸入、結果同步及手部繪圖。
- `camera_view.py`：單純的鏡頭測試。

## 啟動

```bash
cd ~/proj/EMG_receiver
source .venv/bin/activate
python mediapipe/hand_tracking.py
```

windows WSL setting 
```bash
usbipd.exe attach --wsl --busid 'busid'
```

按 `q`、`Esc` 或關閉視窗即可結束。若要指定攝影機：

```bash
python hand_tracking.py --camera /dev/video0
```

由 `make -C exg_program2` 啟動時，相機先維持即時預覽；EXG 視窗的 Start
按鈕會同步開始錄影，Stop 則同步結束。資料保存在同一個
`sessions/YYMMDD_N/`：

```text
camera.mp4
camera.csv
camera_frames.csv
camera_recordingTime.txt
```

`camera_frames.csv` 將每個 MP4 frame index 對到實際 Unix nanosecond。時間檔
同時記錄 Start／Stop 按鈕時間以及相機第一個與最後一個實際影格時間。
相機辨識 CSV 的時間軸固定為 20 FPS，也就是 `time_s` 每列增加 0.05 秒；
每個時間點會選擇來源時間最接近的 MediaPipe 辨識畫面。

若不使用 EXG Start／Stop，而要單獨將整段相機執行期間輸出為 CSV，仍可自行指定：

```bash
python hand_tracking.py --csv-output data/my_camera_session.csv
```

CSV 主要欄位如下：

- `frame_index`、`time_s`：20 FPS 的固定索引與相對秒數。
- `timestamp_ns`：Unix epoch nanoseconds，與 `exg_program2` 的
  `sample_timestamp_ns` 使用相同的 PC monotonic-to-epoch 時基，可直接做
  nearest/interval join。
- `timestamp_iso`：由同一個 `timestamp_ns` 產生、包含時區的易讀時間。
- `source_frame_time_s`、`source_frame_timestamp_ns`：實際被選中的辨識畫面
  相對時間與 Unix ns；要對齊實際影像內容時，優先使用後者。
- `gesture`：`OPEN`、`FIST` 或 `OTHER`。
- `hand_detected`：有偵測到手為 `1`，沒有手為 `0`；沒有手也會歸在 `OTHER`，但位置留空。
- `hand_x`、`hand_y`：手掌中心的正規化座標，左上角為 `(0, 0)`、右下角為 `(1, 1)`。
- `gesture_score`、`handedness`、`handedness_score`：手勢與左右手辨識資訊。

程式預設要求鏡頭使用 `MJPG`、`640x480`、`30 FPS`，並使用兩幀擷取緩衝。Webcam C170 經 WSL/USBIP 實測使用單幀緩衝時只剩約 12.4 FPS，兩幀則可維持約 25 FPS。啟動時會印出鏡頭實際接受的格式。也可以調整解析度、要求的 FPS 與畫面 FPS 警示門檻：

```bash
python hand_tracking.py --width 640 --height 480 --fps 30 --min-fps 20
```

如果啟動訊息顯示鏡頭本身只接受 15 FPS，軟體無法產生 20 張不同的實際影像；請先以 `v4l2-ctl --list-formats-ext -d /dev/video0` 確認該鏡頭在指定解析度下支援的 MJPG 幀率，並增加環境亮度，避免自動曝光把幀率降到一半。

若要調整手勢的最低信心分數：

```bash
python hand_tracking.py --gesture-confidence 0.6
```

## WSL 攝影機

若看不到 `/dev/video0`，先在 Windows PowerShell 執行：

```powershell
usbipd list
usbipd bind --busid 4-2
usbipd attach --wsl --busid 4-2
```

其中 `4-2` 要換成 `usbipd list` 顯示的攝影機 BUSID。
