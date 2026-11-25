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

WSL 內建的對時會讓 Linux 時鐘跟著 Windows 時鐘走。Ubuntu 另外啟用的
systemd-timesyncd 則對準網路時間；兩者不一致時會互相拉扯，讓時鐘快 8% 並每 30
秒左右往回跳 2 秒多，造成畫面卡頓與時間對齊錯誤。`make dev`／`make attach-usb`
偵測到這個狀況時會提示，每台電腦執行一次即可修正：

```bash
make fix-wsl-clock
```

> 開發 reload 會正常關閉舊 process；若當時正在錄製，該 session 會以 interrupted
> 完成收尾。需要不中斷的實機錄製時，請勿同時修改原始碼。

網站會依 `device_name` 的廣播名稱自動連接 EXG，不顯示 USB 清單。程式預設值統一
定義於 `src/emg_receiver/constants.py` 的 `DEFAULT_DEVICE_NAME`，設定、接收服務與
診斷工具共用。每台電腦可在 `emg_receiver.yaml` 設定 `device_name` 覆寫網站的連線目標。
Webcam 是選用裝置，未接上時仍會啟動核心服務；WSL2 預設來源為 `/dev/video0`。

## 穩定啟動

macOS：

```bash
make run
```

第一次使用時，macOS 會詢問 Bluetooth 與 Camera 權限；若曾拒絕，請至
`System Settings → Privacy & Security → Bluetooth / Camera` 開啟終端機或 Python
啟動器的權限。

macOS 固定使用 Mac 內建鏡頭，即使設定檔曾保存數字 source，也會重新對應內建
鏡頭的 OpenCV 編號。找不到或無法開啟內建鏡頭時，不會改用 iPhone 接續互通相機
或其他自動選取來源。WSL2 仍使用設定的 `/dev/video0` 等裝置路徑。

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
MediaPipe 與其他 module 結果；`/api/v1/waveform` 只傳每個新到 EXG batch 的
binary incremental frame，不重送整段歷史。瀏覽器以固定五秒 TypedArray ring buffer
保存預覽，前景頁面用 `requestAnimationFrame` 目標 60 FPS 重畫。60 FPS 是畫面更新率，
不會把 sensor batch 拆分、複製或限速成 60 個封包。Live 波形只顯示 CH1–CH4，
不再包含 ACC 圖表或傳輸 ACC 預覽資料。

Live 與錄製同時支援 `TS01` 及舊版 232-byte ACC＋四通道 EXG 封包，自動依封包格式選擇。
沒有 `TS01`／`SR01` 的裝置仍可顯示與錄製：沿用原始四通道電壓與 1–250 樣本計數，
以 250 Hz 和電腦封包接收時間估計時間軸；計數可辨識的遺失樣本會保留時間間隔。
時間估計沿用既有 packet-arrival clock fit，長時間觀測後可反映主機計時的速率偏差。
畫面顯示 `TIME SYNC: HOST`，10 秒暖機完成後即可 START，STOP 不等待裝置同步回覆。
有 `TS01` 的裝置仍沿用原本 RTC tick／`SY01`–`SR01` 同步或 packet-arrival fallback。

舊版錄製的 `exg/time_sync.json` 會寫入 `fit.source: host_sample_counter`、
`synchronized: false`、`sensor_tick_kind: sample_counter`；此時 CSV 的 `sensor_tick`
欄位代表展開後的樣本索引。這些時間是依主機接收時間估計，不能視為裝置同步的取樣時間。

Live EXG 的五秒視窗以最新樣本的 Unix `timestamp_ns` 為基準，並以瀏覽器的
`performance.now()` 推進封包之間的畫面，不依賴瀏覽器與 WSL／macOS 的牆上時鐘一致。
顯示時不更動來源時間戳記，也不影響錄製資料。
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
video FPS；seek 會先找最近 camera frame，再換算 MP4 media time。CH1–CH4 從 raw data
套用 Review 選用的 display bandpass；Live 與 Review 各自保留顯示 filter，設定不寫入
session，調整後 Review 會重新濾波並保留播放位置。Camera、EXG、保存的
MediaPipe landmarks、135° Body State、既有 module CSV 與模型結果都以同一 playhead
顯示在同一個 5 秒視窗，時間軸由左至右為 `-2.5 → 0 → +2.5 s`，中央為目前播放
時間；播放時波形由右往左通過 0 秒。

Review 由同一個播放時鐘更新波形、骨架與時間線，與 Live 共用目標 60 FPS 的繪圖排程，
避免高更新率螢幕每秒重畫整個畫面數百次；暫停時停止動畫。每個通道只保留
一張涵蓋兩個可見視窗的波形影像，播放時平移取用；seek、切換資料或尺寸改變時替換，
不隨播放時間累積快取。波形與髖角座標背景也會共用快取，避免逐幀重畫固定座標。
播放中的時間以影片事件為錨點，透過單調時鐘連續推進，避免 Firefox 低頻更新
`video.currentTime` 時波形跟著逐格跳動；緩衝等待、暫停、seek 與速度變更會重新對齊影片。

Live 與 Review 都提供 `Hip Angle` module，用 x-y 曲線顯示髖關節角度：x 為時間
（秒），y 為角度（0–180°）。沿用既有 `hip_angle` 定義，取左右兩側 3D world pose
的「肩膀－髖－膝」夾角平均，站直約 180°、彎曲成直角約 90°。Live 啟用時自動共用
Body State 與 Camera；Review 直接使用已保存的姿態資料，可獨立開關，不需重錄。

Live 的 `03 CAMERA` 下方可選擇 `LABEL 儲存方式`，由 Body State 產生標記：
原模式保留雙膝平均角度 ≥135° 的坐下／站立判定，以及前 700 ms 髖角最低點的起立標記。
膝蓋模式取左右膝角度較小值，嚴格 >130° 為 `STANDING`，否則為 `BEND_KNEE`；
每次 `BEND_KNEE → STANDING` 都回溯前 0.7 秒（包含轉換影格）找最小髖角，
保存該影格時間作為 label 的 t = 0；同角度取最早影格，不要求維持站立一段時間。
未偵測到姿態時保留 `UNKNOWN`，不跨越 UNKNOWN 產生轉換。
選項保存到設定檔，錄製期間鎖定；session 保存所用模式，Review、Preprocessing 和模型資料集
會按該次模式讀取標記。兩種模式均沿用 `sit_to_stand.csv` 的時間戳格式，
膝蓋模式的 summary 計數欄位為 `bend_knee_to_standing_count`。

第三個 `PREPROCESSING` 分頁用來比較每次起立的波形。左半邊依
`sit_to_stand.csv` 的時間點對齊到 t = 0，每個事件只用一張圖顯示 −1 到 +4 秒的
CH1–CH4、髖角與起立紅線；EMG 使用左側 mV 軸，髖角使用右側 0–180° 軸。
中間 1/4 可選取多筆 session、切換 Raw／顯示用 bandpass／既有模型的
5 秒 trailing median + 5–70 Hz preprocessing，並切換顯示通道與共用振幅刻度。
預設不選取 session；顯示流程預設使用目前 Live 的 bandpass 參數。
勾選／取消 session、切換流程或修改 bandpass 參數後自動更新波形。
每筆 session 旁的 `RENAME` 會實際重新命名資料夾，清單、epoch、Fast View 與 Review 同步使用新路徑；
`session.json` 的 `display_name` 同步更新，錄製時的 `session_id` 與資料內容保留。
提交並推送 session 後，其他電腦拉取也會取得相同的資料夾名稱。

旁邊的 `DELETE` 確認一次後刪除整個 session，包含原始 EMG、影片、姿態與 labels。
刪除後同步移除清單、epoch 與該 session 的預覽／Review 選擇。

原始電壓保留 V 值，圖上刻度換算成 mV。
各 epoch 的 Y 軸預設固定為 ±0.4 mV；可切換成主要波形的 1–99 百分位縮放或完整範圍。
Y 軸選項不記憶，每次進入 Preprocessing 都恢復固定 ±0.4 mV、Y ×1 與關閉共用刻度。
每張圖另有 Y ×1／×2／×4／×8 放大選項，超出顯示範圍的點會標示數量；資料不被裁切。
OVERLAY 可勾選 MAV `mean(abs(x))`、RMS `sqrt(mean(x²))`、RMC `cbrt(mean(abs(x)³))`；
每項統計都可分別勾選 CH1–CH4，與上方波形通道的勾選互相獨立；預設顯示四個通道的 RMS。
各曲線使用目前所選濾波結果的最近 0.1 秒滑動視窗（250 Hz 下為 25 個樣本），
每個取樣點都更新，沿用 CH1–CH4 的顏色，以虛線／實線／點線區分 MAV／RMS／RMC。
尚未累積完整視窗或含模型初始空值的區段留白；統計與濾波均先處理完整 session 再切 epoch。
每張 rise 圖的「在 Review 查看」按鈕可直接切換到對應 session，並暫停在該次起立時間點。
每個 epoch 的 `DELETE` 會要求一次確認，取消就不會刪除。
確認後移除 `sit_to_stand.csv` 中的該筆 label、更新計數，並在 session metadata 保存刪除紀錄，
Review 與模型資料集重新計算時也會排除它。原始 EMG、影片及姿態資料保留。
若刪除正在 Fast View 查看中的 epoch，播放與預覽選擇會清除；其他 epoch 的縮放保留。
最右側 1/4 是 MediaPipe `FAST VIEW`：點選任一 epoch 的 `FAST VIEW`，直接播放該次
起立前 1 秒到後 4 秒的錄製片段，骨架依原始時間戳與影像對齊。可播放／暫停、拖曳進度；
進度條的紅色標記指出起立 t = 0，並列出相對錄影片段起點的起立秒數。
可用 `SHOW VIDEO`／`HIDE VIDEO` 切換相機影像；骨架會繼續顯示。離開 Preprocessing
會暫停預覽。
所有流程先處理完整 session 再切視窗，保留既有濾波歷史；波形比較只讀錄製資料。

`EVENT` 可切換 `RISE`（坐 → 站）與 `SIT`（站 → 坐）。坐下事件由
`plugins/mediapipe_body_state/predictions.csv` 即時推算：找到 STANDING 之後第一個
SITTING 影格（中間短暫的 UNKNOWN 會略過，前一個 STANDING 須在 1.5 秒內），
往前 1.5 秒內髖角第一次 < 160° 的影格就是 t = 0；若都沒有低於 160°，則以 SITTING 影格為 t = 0。
SIT epoch 一樣切 −1 到 +4 秒，另以淡紅虛線標出進入 SITTING 的時間、右側角度軸標出 160° 參考線。
刪除 SIT epoch 只在 `session.json` 的 `deleted_sit_labels` 留下紀錄，不改動 `sit_to_stand.csv`。
`ERP · 4–40 Hz ZERO-PHASE` 流程以 4 階 Butterworth 對整段錄製前後各濾一次（無相位延遲），
與下方 ERP 圖使用同一個濾波。

起立／坐下 ERP（CH1–CH4 疊圖，平均 ± SEM）：

```bash
PYTHONPATH=src:. .venv/bin/python -m emg_receiver.tools.plot_erp 20261125_163953_1
```

輸出 `sessions/<session>/analysis/erp_rise.png`、`erp_sit.png` 與對應的 CSV（每個時間點的平均與 SEM，mV）。
epoch 與 Preprocessing 頁的 RISE／SIT 視窗相同，已刪除的 label 不列入；兩張圖使用相同 Y 軸。
可一次給多個 session 合併平均，此時需指定 `--output-dir`。
加 `--signal rms` 改畫 Preprocessing 頁的 0.1 秒滑動 RMS，輸出 `erp_rms_*.png`、CSV 與左右並排圖；
樓梯模式的檔名為 `step_up`／`step_down`。

錄製結束（STOP）與在 Preprocessing 刪除 epoch 後，server 會在背景自動重畫該 session 的 RMS ERP，
不必手動執行；連續刪除會合併處理，最後一定依最新的 label 重畫。某事件的 epoch 全刪光時，舊圖與並排圖會一併移除。
沒有 `sit_to_stand.csv`（未開相機）的錄製會略過。畫圖需要 matplotlib，已列入相依套件，
舊環境請重新執行 `make install`。

Review 與 Preprocessing 的顯示選項、session 選擇與播放位置會保存在瀏覽器，
切換 mode 或重新整理後保留。包含濾波、通道與統計 overlay、相機影像開關；
Review 的 Hip Angle／Camera Label 開關也會記憶。返回錄製片段時保留位置並暫停，
Preprocessing 的 Y 軸依上述預設重設。Live 的通道與濾波沿用既有設定檔保存。

`02 MODULES` 也會列出 `demo_model/artifacts/runs/*/models/*/model.npz` 中 checksum 驗證成功的
registry artifacts。model ID 為 `<run-id>--<architecture>`，所以 0.5 秒與 1.0 秒的
logistic／MLP／CNN 各版本模型可分別 ENABLE／DISABLE，也能同時執行。Live 模型結果走
既有 EXG stream，Review 第一次要求某個 session/model 組合時做 offline replay，之後
在 server 與 browser 都使用快取；這些 model modules 不參與錄製，也不寫 session CSV。
Review replay 使用曾參與訓練的現有 sessions，因此是 final-model visualization，不是
held-out evaluation。

`02 MODULES` 的 `Baseline · CH2 & CH3 RMS` 可獨立啟停，不需要相機或訓練模型。
CH2、CH3 先使用固定 4–40 Hz bandpass，再以最近 0.1 秒（25 個樣本）計算 RMS，
每個樣本更新一次；CH2 RMS 嚴格大於 1.5 mV 且 CH3 RMS 嚴格大於 2.5 mV 時為 `STANDING`（起立），
否則為 `SITTING`（坐下），等於門檻也判為坐下。沒有額外平滑或 cooldown。
此濾波範圍獨立於畫面的顯示濾波設定。啟用後，錄製會將狀態與兩通道 RMS（mV）
寫入 `plugins/baseline/predictions.csv`，Review 會顯示對應的狀態時間軸。
Review 的 Baseline 開關獨立於 Live；若錄製時未啟用 Baseline，會從該 session 的原始 EXG
以相同的 4–40 Hz 濾波與 0.1 秒 RMS 重播計算，不會改寫錄製檔案。
Live 與 Review 的 Baseline 圖同步疊加 CH2（藍色）、CH3（黃色）的 RMS 曲線與
同色門檻虛線（CH2 0.15 mV、CH3 0.25 mV），並顯示當前兩通道的 RMS 數值；
曲線與狀態色帶共用來源時間戳。

## 診斷與重新訓練

不啟動網站也能擷取 TS01／SY01／SR01、tick rate、sample rate 與原始 JSONL：

```bash
PYTHONPATH=src .venv/bin/python -m emg_receiver.cli diagnose-time-sync \
  --output time-sync-capture.jsonl
```

它共用 `DEFAULT_DEVICE_NAME` 的預設名稱；只有需要覆寫時才使用 `--device-name` 或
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

- BLE 會依 `device_name` 自動尋找裝置，也可從 API 掃描後指定裝置。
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
首頁與靜態資源統一使用 `Cache-Control: no-cache` 和 ETag，重新載入時檢查檔案是否更新；
前端 import 使用固定路徑，不需逐檔維護日期版本號，避免新舊通訊模組混用。

## 錄製資料

新錄製使用 schema v1：

```text
sessions/<session-id>/
├── session.json
├── events.ndjson
├── sit_to_stand.csv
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
camera frames 與模型結果也使用 Unix nanosecond，可直接對齊。目前韌體的 TS01 tick
比 SR01 時間早約 0.9 秒（點電極時波形其實立即反應），因此 fit 另外加上
`arrival_offset_ns`：取最近 10 秒封包中「抵達時間減最新樣本時間」的最小值，讓最快
抵達的封包延遲為 0，並寫入 `exg/time_sync.json`。韌體修正後這個值會自動降到幾毫秒。協定細節見
[`docs/PROTOCOL.md`](docs/PROTOCOL.md)。Camera 的 `timing.json` 會保留要求值與
實際 negotiated resolution／FPS／codec；`predictions_20hz.csv` 是舊分析流程可用的
固定 20 Hz nearest-observation 相容輸出。

Body State 的 `predictions.csv` 保存 `frame_id`、`timestamp_ns`，以及 MediaPipe
index 0–32 的完整 normalized pose 與 world pose raw data。每個 landmark 的 `x`、
`y`、`z`、`visibility`、`presence` 都是獨立 CSV 欄位（例如 `pose_0_x`、
`world_32_presence`），不是 JSON；狀態、膝角與其他衍生 feature 不寫入 CSV，供後續
data preprocessing 自行計算。`summary.json` 的 `sit_to_stand_count` 記錄錄製範圍內
`SITTING` 轉為 `STANDING` 的次數，方便快速估計該筆資料量。

錄製 Body State 時，session 根目錄另存 `sit_to_stand.csv`，每列的 `timestamp_ns`
是一次起立瞬間的 Unix nanosecond。每次 `SITTING` → `STANDING` 切換時，在切換點
往前 0.7 秒（包含兩端）的錄製姿態中找出最小髖關節夾角，取該幀的時間；同角度時
取最早一幀。沒有起立事件時只保留欄位名稱。

## 驗證

```bash
make test
```

實機發佈前依 [`docs/hardware-smoke-test.md`](docs/hardware-smoke-test.md) 分別在
WSL2 與 Mac M1 執行一次。
