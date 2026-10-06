# EEG／EXG BLE 接收與錄製工具

這個專案是一個 4 通道 EEG／EXG BLE 接收、顯示與錄製程式，主要流程如下：

```text
背景掃描並自動選擇 EXG_34DA4082 BLE 裝置
→ 連線 Nordic UART Service
→ 接收並驗證 TS01 封包
→ 解碼 4 通道訊號
→ Tkinter 即時顯示
→ 將未濾波資料與時間戳存成 CSV
```

主要程式是 `realtime_exg_custom_sync.py`，感測器額定 tick 頻率位於
`sync_config.yaml`。連線後會先執行 `SY01`／`SR01` 初始同步，並利用波形累積
2500 samples 的約 10 秒 warm-up 繼續同步；錄製期間維持背景同步，Stop 後
再做最後一輪同步，以校正板端與 PC 的 offset 及速度差。
實機逆向確認的 byte-level 格式見 [PROTOCOL.md](PROTOCOL.md)。

## 一鍵啟動

在專案根目錄執行：

```bash
make -C exg_program2
```

Makefile 會依 VID:PID 動態尋找 Intel 藍牙 `8087:0026` 與 Webcam C170
`046d:082b`，需要時完成 bind／attach，然後同時啟動：

- `exg_program2/realtime_exg_custom_sync.py`
- `mediapipe/hand_tracking.py --camera /dev/video0`

相機沿用 `mediapipe/` 的 MJPG、640×480、30 FPS 與雙 buffer 設定。關閉任一
程式或按 `Ctrl+C` 會一併清理兩個程序。若只需其中一項，可使用
`make -C exg_program2 run-exg` 或 `make -C exg_program2 run-camera`。

## Session 資料夾與同步錄影

按下 EXG 視窗的 Start 時，程式會在專案根目錄的 `sessions/` 建立新資料夾：

```text
sessions/YYMMDD_N/
```

`N` 是當天從 1 開始的流水號。Start 同時開始 EXG 與相機錄影，Stop 同時
停止兩者。每個資料夾包含：

```text
exg.csv
exg_recordingTime.txt
camera.mp4
camera.csv
camera_frames.csv
camera_recordingTime.txt
session.json
```

`session.json` 保存按鈕事件的共同起訖時間；`camera_frames.csv` 將每個影片
frame index 對到實際 Unix nanosecond。相機時間檔另外保存第一個實際影格與
影片實際結束的時間，方便檢查啟動延遲及對齊資料。

## 主要資料規格

- 額定取樣率：250 Hz。CSV timestamp 由 `SY01`／`SR01` clock fit 將感測器 tick 映射到 PC Unix nanosecond；超過 30 秒的觀測會估計實際速度差。
- BLE 封包通道數：4；目前接收端只啟用 CH1
- 每個 BLE 資料封包：232 bytes
- 每個封包含每通道 13 筆取樣
- 即時緩衝區：額定 10 秒、2500 點（依實測取樣率約 9.98 秒）
- 顯示範圍：±450 µV
- BLE 使用 Nordic UART Service：
  - RX：電腦寫命令給感測器
  - TX：感測器通知電腦

## 一般函式與資料類別

### `build_plot_specs(available_channels)`

程式開頭有四個接收端開關，目前設定為：

```python
CH1_ENABLED = True
CH2_ENABLED = False
CH3_ENABLED = False
CH4_ENABLED = False
```

程式會由這些開關產生通道設定，例如全部開啟時會是：

```python
[(0, "CH1"), (1, "CH2"), (2, "CH3"), (3, "CH4")]
```

它會確認：

- 通道編號是 `0～3`
- 通道不可重複
- 標籤不可為空或重複
- 至少要選一個通道

最後轉成程式內部使用的 `("exg", channel_index, label)` 格式。

### `RecordingResult`

包裝錄製完成後的結果：

- `csv_path`：CSV 路徑
- `timing_path`：錄製資訊文字檔路徑
- `sample_count`：總取樣數

### `TimedPacket`

代表一個成功解碼的封包：

- `first_tick`：第一筆資料的感測器 tick
- `last_tick`：最後一筆資料的感測器 tick
- `counters`：13 筆 sample counter
- `exg`：4 個通道的電壓陣列

## `RecordingSession`：檔案錄製管理

### `__init__(available_channels)`

建立錄製器、記住所選通道，並初始化 CSV 狀態、取樣數量與錄製開始時間。

### `start(save_directory, csv_filename, start_time=None, start_epoch_ns=None)`

開始錄製：

1. 驗證資料夾和檔名。
2. 自動補上 `.csv`。
3. 建立輸出資料夾。
4. 防止覆蓋既有檔案。
5. 建立暫存格式 CSV；完成 clock fit 後才加入最終 `sample_timestamp_ns`。

由 GUI Start 建立 session 時，固定使用以下錄製資訊檔名：

```text
exg_recordingTime.txt
```

### `write_exg_packet(exg, sample_ticks)`

把一個封包的 13 筆資料寫入 CSV：

- 只寫設定中選取的通道
- 每一個 sample 寫一列
- 保存每筆 sample 的展開後感測器 tick，供 Stop 時統一套用 clock fit
- 保存的是未濾波資料

### `stop(stop_time, fit, epoch_anchor)`

關閉原始 CSV，使用全部初始、背景與結束同步 observations 擬合 tick-to-PC
模型，再以暫存檔原子重寫最終 CSV。`exg_recordingTime.txt` 會記錄 accepted
exchanges、clock skew 與擬合後的 sensor tick rate。

最終 CSV 格式大致如下：

```csv
sample_timestamp_ns,CH1
1790690000000000000,...
```

關閉的通道仍存在於板子傳來的 BLE 封包，但接收程式不會緩衝、濾波、繪圖
或寫入 CSV。這些開關不會修改 ADS129x 硬體暫存器；要讓浮接通道不參與
BIAS/RLD，仍需修改並重新燒錄相符版本的韌體。

### `abort()`

寫檔發生不可恢復錯誤時，關閉檔案並停止錄製。未完成的 CSV 會保留下來供檢查。

## 訊號處理

### `butter_bandpass(low, high, fs, order=4)`

建立 Butterworth band-pass filter 的係數。

### `ecg_bandpass(x, fs)`

套用以下濾波設定：

- 0.5～40 Hz
- 四階 Butterworth
- `filtfilt` 零相位濾波

雖然函式名稱是 `ecg_bandpass`，實際上程式把它套在所有 EXG／EEG 顯示通道。它只影響畫面，不影響 CSV 原始資料。

### `decode_232_packet(packet, gain=24)`

負責解碼 232-byte 感測器封包：

1. 檢查封包長度。
2. 檢查封包頭尾標記。
3. 確認協定字串是 `TS01`。
4. 讀出 24-bit 範圍內的 first/last tick。
5. 解出 4 個通道，每通道 13 筆資料。
6. 驗證四個通道的 sample counter 相同。
7. 將 24-bit ADC 二補數轉成有號數值。
8. 使用下式換成 Volt：

   ```python
   ADC_value * 4.5 / gain / 2**23
   ```

9. 檢查 sample counter 是否在 `1～250` 間連續循環。

無效封包會回傳 `None`，有效封包回傳 `TimedPacket`。

`BAT` 變數會改變尾端標記所在的位置，目前是普通模式 `False`。

## `BLESensor`：BLE、GUI 與整體控制

### `__init__()`

整個應用程式的初始化中心，負責：

- 載入感測器 tick 頻率
- 建立錄製器
- 建立 thread lock 與 queue
- 初始化 BLE 與 tick 狀態
- 建立 Tkinter 視窗
- 啟動時先隱藏監看視窗，收到第一個合法 `TS01` 串流後才顯示
- 建立 Start／Stop 按鈕
- 建立 Matplotlib 波形圖
- 建立 Start 紅色實線、Stop 紅色虛線，以及初始 10 秒濾波完成的黑色線
- 建立每通道 10 秒緩衝區
- 每 40 ms 排程一次 `update_plot()`

錄製狀態依序是：

```text
ready → recording → stopping → ready
```

### `toggle_recording()`

Start／Stop 按鈕的入口：

- `ready` 時呼叫 `start_recording()`
- `recording` 時呼叫 `stop_recording()`

### `start_recording(start_time=None)`

開始錄製前先確認：

- 已收到相容的 `TS01` 串流
- 初始 `SY01`／`SR01` clock fit 已達最低 accepted 門檻
- 已累積 2500 samples，完成約 10 秒波形與時間同步 warm-up
- BLE client 存在
- 狀態是 `ready`

按下後立即建立 CSV、開啟 `capture_active`、把按鈕改成 Stop，並在圖上
留下紅色實線，同時每隔設定秒數執行背景 clock sync。Start 在 warm-up 完成
前保持停用；既有圖形緩衝區與濾波資料不會清空或重啟。

### `stop_recording(stop_time=None)`

停止把新資料標記為錄製資料，把 queue 裡尚未寫入的錄製封包全部寫完，
立即將 `session.json` 標記為 stopped 讓 camera 停止，然後非同步執行最後
一輪 clock sync、擬合完整錄製區間的速度差並完成 CSV。即時圖與濾波狀態
繼續更新。

### `_write_raw_exg(exg, sample_ticks)`

包裝 `recorder.write_exg_packet()`。如果寫檔失敗，會停止 capture、abort 錄製器，並顯示不完整 CSV 的位置。

### `update_plot()`

每 40 ms 執行：

1. 從 thread-safe queue 取出封包。
2. 若正在錄製，先將未濾波資料寫入 CSV。
3. 不論是否錄製，都將每通道的 13 筆資料放入滾動緩衝區，提供即時預覽。
4. 緩衝區滿 2500 點後做 0.5～40 Hz 濾波。
5. 扣除平均值，移除 DC offset。
6. 累積滿 10 秒並開始顯示正常濾波波形時，留下帶白色外框的黑色線。
7. 更新 Matplotlib 波形與事件線；標線隨 rolling window 左移，離開畫面後隱藏。

雖然保存了 10 秒資料，畫面顯示最新 1250 點，也就是約 5 秒。舊版取
ring buffer 的中間 1250 點，導致畫面固定落後最新樣本約 2.5 秒；這個
顯示延遲已移除。

### `on_close()`

處理視窗關閉：

- 正在錄製：先正常停止、存檔，再關閉
- 正在停止：等待停止完成
- 其他狀態：直接關閉

### `_destroy_window()`

清理 GUI：

- 設定離開旗標
- 主動等待 `BleakClient.disconnect()`，避免程序結束後 BlueZ 保留連線
- 取消 Tkinter timer
- 銷毀視窗

### `start()`

啟動整個程式：

- 背景 daemon thread 執行 asyncio／BLE
- 主執行緒執行 Tkinter `mainloop()`

```text
Tkinter 主執行緒 ← Queue → BLE asyncio 執行緒
```

終端按一次 `Ctrl+C` 會排程非阻塞清理並關閉 Tk；若底層驅動仍未退出，
再按一次會強制結束程序。signal handler 不等待 BlueZ disconnect，避免關閉時卡住。

### `async_main()`

BLE 執行緒入口：

1. 保存目前 asyncio loop。
2. 掃描並選擇裝置。
3. 執行連線工作。

### `scan_and_select_device()`

程式每次掃描 8 秒，自動選擇 advertised name 為 `EXG_34DA4082` 的裝置，
不要求在終端輸入 index。找不到時等待 2 秒並持續重掃；掃描、選擇及連線
嘗試會立即輸出在終端。尚未收到相容的 `TS01` 前不會顯示監看視窗。

## 感測器時間命令

### `build_datetime_cmd()`

建立設定感測器日期時間的命令：

```text
55 03 06 YY MM DD HH mm SS AA
```

時間來自電腦本地時間。

### `_write_cmd_safe(client, data, prefer_response=True)`

寫 BLE characteristic 時，優先使用指定的 write-with-response 模式；失敗時自動改用另一種模式，以兼容不同 BLE 裝置或平台。

### `_ui(callback, *args)`

把 BLE 背景執行緒的 GUI 操作轉交回 Tkinter 主執行緒，避免跨執行緒直接操作 GUI。

## BLE 連線與通知

### `ble_task()`

BLE 長時間工作迴圈：

1. 連線選定裝置。
2. 重設封包和 tick 狀態。
3. 將目前日期時間傳給感測器；新版韌體會非同步重設 RTC/counter。
4. 等待 1 秒讓 RTC reset 完成。
5. 日期命令完成後才訂閱 TX notification，避免混合重設前後的 tick epoch。
5. 維持連線。
6. 一秒後自動嘗試重連同一裝置。

### `_connection_lost()`

斷線時：

- 停用 Start 按鈕
- 正在錄製則啟動停止流程
- 其他狀態顯示 BLE disconnected

### `_clock_lost()`

感測器 tick 出現無法判斷的 rollover／epoch 時：

- 錄製中就停止
- 等待新的合法串流

### `notify_handler(sender, data)`

這是最核心的 BLE notification callback。`NUSStreamParser` 先把
notification 視為 byte stream，能處理切片、合併與雜訊；錄製程式只處理
`TS01` 訊號資料，其他訊息會略過：

- 將 BLE fragment 加入 streaming parser
- 依 `AD DE TS01` 與 232-byte 長度恢復封包邊界
- 呼叫 `decode_232_packet()`
- 使用 `expand_packet_ticks()` 產生 13 個 sample tick
- 拒絕時間倒退的封包
- 透過 counter 偵測封包遺失
- 第一次收到合法資料時啟用 Start 按鈕
- 所有合法資料都放入 GUI queue，並標記封包當下是否正在錄製

### `_stream_ready()`

收到第一個合法 `TS01` 封包後顯示監看視窗；只有初始 clock sync 也成功後
且累積滿 2500 samples 後，才啟用 Start 按鈕並顯示
`Ready (waveform and clock synchronized)`。

## `sync_config.yaml`

即時錄製使用的時間設定如下：

| 設定 | 用途 |
|---|---|
| `sensor_tick_hz: 32768` | 感測器額定 tick 頻率；已與 EXG_34DA4082 的實機量測比對 |
| `initial_exchanges: 24` | 連線後建立初始 offset 的交換次數 |
| `minimum_initial_accepted: 6` | 未達此門檻時不開放錄製 |
| `background_interval_s: 5` | 10 秒 warm-up 與錄製期間的背景同步週期 |
| `background_exchanges: 3` | 每次背景 burst 的交換數 |
| `final_exchanges: 10` | Stop 後補強區間終點 clock fit 的交換數 |
| `response_timeout_ms: 1000` | 單次 `SR01` 等待上限 |
| `lowest_rtt_fraction: 0.25` | 每個 burst 僅使用最低 RTT 的比例 |

## 啟動入口

程式啟動入口是：

```python
if __name__ == "__main__":
    BLESensor().start()
```

## `time_sync.py` 與韌體相容性

即時錄製程式使用 `time_sync.py` 的 24-bit tick 展開、13 筆 sample 插值、
低 RTT observation 篩選、clock fit 與 monotonic-to-epoch 轉換。跨過半個 tick
週期時會拒絕猜測 rollover 次數。初始同步不足時 Start 維持停用；背景交換
失敗時保留既有 observations，Stop 的最後同步失敗時仍以先前模型完成檔案。

附帶舊韌體沒有 `TS01`、`SY01`、`SR01` 訊息，且其 232-byte 資料封包配置與這支接收程式不同，因此無法作為現行協議的依據。2026-09-30 已透過 usbipd / WSL 連線 EXG_34DA4082：收到合法 `TS01`，兩輪共 20 次 `SY01` 均收到對應的 `SR01`。與 Windows QPC 比對後，封包 tick 與同步 tick 的頻率分別約 32768.21 Hz 與 32767.80 Hz，支持目前設定的 `sensor_tick_hz: 32768`。

同次測試發現 WSL `perf_counter_ns()` 的增長速度約為 Windows QPC 的 1.08333 倍，且啟動日期時間命令後有一次 tick / counter 重設。接收器會拒絕無法接續的 tick，診斷程式則分開分析重設前後的資料。此環境的絕對 `sample_timestamp_ns` 尚未驗證；修復 WSL 計時或改用 Windows 原生環境後需重測。時鐘擬合會保留長時間觀測到的實際斜率，不會把較大的 PC 時鐘偏差悄悄改回額定頻率。感測器時間戳究竟在 ADC 取樣、SPI 讀取或其他處理時點擷取，仍需現行韌體原始碼或協議說明才能確認。

量測摘要保存在 [diagnostics/time_sync_verification_20260930.json](diagnostics/time_sync_verification_20260930.json)。

後續 90 秒重測收到 1580 個合法 `TS01` 封包，41 次同步均收到回覆，沒有 counter 不連續或可見的封包 tick 缺口。以連續封包的累積取樣數比對 Windows QPC，量到約 250.466 Hz；前後半段分別約 250.467 / 250.463 Hz。這個計算不以 250 Hz 反推 tick 頻率，counter 的 `1～250` 循環只用於驗證封包順序。

同輪 WSL 單調計時比 Windows QPC 快 8.3333%，即 Windows 每經過 60 秒，WSL 約經過 65 秒；WSL UTC 時鐘與 Windows UTC 相差約 -1.41～-3.89 秒，並有 3 次約 2.5 秒的回調。對 20 次未參與擬合的同步回覆，時間模型的 midpoint 殘差 RMS 約 1.67 ms，95% 絕對殘差約 3.33 ms。這是同步回覆的交叉檢查，沒有證明 ADC 取樣事件的絕對精度。詳細數據見 [diagnostics/time_sync_recheck_20260930.json](diagnostics/time_sync_recheck_20260930.json)。

2026-10-01 重啟後再次比較 24 個 Windows QPC 樣本，WSL
`perf_counter`/QPC 比率為 0.999892，先前的 8.333% 計時故障已不存在；短測
最後的 WSL/Windows UTC 差約 0.85 ms。結果見
[diagnostics/host_clock_recheck_20261001.json](diagnostics/host_clock_recheck_20261001.json)。

開發板重新開機後完成 45 秒端到端驗證：收到 840 個連續 `TS01` 與
20/20 個 `SR01`，沒有 counter/tick gap、duplicate 或 clock reset。WSL
`perf_counter`/Windows QPC 比率為 0.9999973；實測取樣率約 250.303 Hz。
production parser replay 840/840 封包全數解碼，沒有丟棄或殘留 byte。
完整摘要見
[diagnostics/time_sync_live_20261001.json](diagnostics/time_sync_live_20261001.json)。

`FS_EXG = 250` 目前只作為顯示與濾波的額定取樣率。封包時間插值直接使用首尾 tick；同步模組中的 250 是 counter 循環範圍，並非每秒取樣數。

## 實機診斷

`diagnose_time_sync.py` 只需要 Bleak，不會啟動 GUI。先掃描具名裝置：

```bash
.venv/bin/python exg_program2/diagnose_time_sync.py
```

在 WSL 連線已交接的藍牙介面，擷取通知、校時回覆並比較 Windows QPC：

```bash
.venv/bin/python exg_program2/diagnose_time_sync.py \
  --address ED:19:34:DA:40:82 --set-device-time \
  --duration 40 --exchanges 12 --interval 3 --windows-clock \
  --output /tmp/exg_sync_probe.jsonl
```

`--set-device-time` 會送出既有的日期時間命令，裝置可能因此重設 tick；`--windows-clock` 僅適用可呼叫 Windows PowerShell 的 WSL。輸出檔必須尚未存在。`protocol_compatible` 只確認訊息格式符合目前接收器，並不代表同步精度或絕對時間已通過驗證。

只測 Python 同步邏輯可執行：

```bash
.venv/bin/python -m unittest discover -s exg_program2/tests -v
```
