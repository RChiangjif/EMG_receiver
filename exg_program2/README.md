# EEG／EXG BLE 接收與錄製工具

這個專案是一個 4 通道 EEG／EXG BLE 接收、顯示與錄製程式，主要流程如下：

```text
掃描 BLE 裝置
→ 連線 Nordic UART Service
→ 接收並驗證 TS01 封包
→ 解碼 4 通道訊號
→ 感測器與電腦校時
→ Tkinter 即時顯示
→ 將未濾波資料與時間戳存成 CSV
```

主要程式是 `realtime_exg_custom_sync.py`，同步參數位於 `sync_config.yaml`。

## 主要資料規格

- 取樣率：250 Hz
- 通道數：4
- 每個 BLE 資料封包：232 bytes
- 每個封包含每通道 13 筆取樣
- 即時緩衝區：10 秒、2500 點
- 顯示範圍：±450 µV
- BLE 使用 Nordic UART Service：
  - RX：電腦寫命令給感測器
  - TX：感測器通知電腦

## 一般函式與資料類別

### `build_plot_specs(available_channels)`

驗證通道設定，例如：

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

建立錄製器、記住所選通道，並初始化 CSV 狀態、取樣數量、感測器 tick 暫存與錄製開始時間。

### `start(save_directory, csv_filename, start_time=None)`

開始錄製：

1. 驗證資料夾和檔名。
2. 自動補上 `.csv`。
3. 建立輸出資料夾。
4. 防止覆蓋既有檔案。
5. 建立 CSV 並寫入通道名稱。

同時準備一個如下名稱的錄製資訊檔：

```text
session01_recordingTime.txt
```

### `write_exg_packet(exg, sample_ticks)`

把一個封包的 13 筆資料寫入 CSV：

- 只寫設定中選取的通道
- 每一個 sample 寫一列
- 同步保存每個 sample 的 sensor tick
- 保存的是未濾波資料

### `stop(stop_time, fit, epoch_anchor)`

完成錄製：

1. 關閉原始 CSV。
2. 利用時鐘模型把每個 sensor tick 轉成 Unix nanosecond。
3. 用暫存檔重寫 CSV，在第一欄加入 `sample_timestamp_ns`。
4. 以 `os.replace()` 原子性替換原 CSV。
5. 寫入錄製起訖時間與 sample 數量。

最終 CSV 格式大致如下：

```csv
sample_timestamp_ns,CH1,CH2,CH3,CH4
1790690000000000000,...,...,...,...
```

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

- 載入同步設定
- 建立錄製器
- 建立 thread lock 與 queue
- 初始化 BLE、tick、同步觀測值等狀態
- 建立 Tkinter 視窗
- 建立 Start／Stop 按鈕
- 建立 Matplotlib 波形圖
- 建立每通道 10 秒緩衝區
- 每 40 ms 排程一次 `update_plot()`

錄製狀態依序是：

```text
ready → syncing → recording → stopping → ready
```

### `toggle_recording()`

Start／Stop 按鈕的入口：

- `ready` 時呼叫 `start_recording()`
- `recording` 時呼叫 `stop_recording()`

### `start_recording(start_time=None)`

開始錄製前先確認：

- 已收到相容的 `TS01` 串流
- BLE client 存在
- BLE event loop 正常
- 狀態是 `ready`

接著切到 `syncing`，執行初始時鐘同步。此時還沒有正式寫入 EEG／EXG 資料。

### `_activate_recording(...)`

初始同步成功後真正開始錄製：

- 建立 CSV
- 保存 epoch anchor
- 清空圖形緩衝區和舊 queue
- 開啟 `capture_active`
- 把按鈕改成 Stop
- 啟動背景時鐘同步

### `stop_recording(stop_time=None)`

停止接收新資料，並把 queue 裡尚未寫入的封包全部寫完，然後執行最後一輪時鐘同步。

### `_finish_stop(stop_time)`

最後同步完成後：

- 用全部同步觀測資料建立 clock fit
- 把 sensor tick 轉成 Unix timestamp
- 呼叫 `RecordingSession.stop()`
- 更新 GUI 顯示儲存位置、接受的同步數量與 clock skew

### `_write_raw_exg(exg, sample_ticks)`

包裝 `recorder.write_exg_packet()`。如果寫檔失敗，會停止 capture、abort 錄製器，並顯示不完整 CSV 的位置。

### `update_plot()`

每 40 ms 執行：

1. 從 thread-safe queue 取出封包。
2. 先將未濾波資料寫入 CSV。
3. 將每通道的 13 筆資料放入滾動緩衝區。
4. 緩衝區滿 2500 點後做 0.5～40 Hz 濾波。
5. 扣除平均值，移除 DC offset。
6. 更新 Matplotlib 波形。

雖然保存了 10 秒資料，畫面實際取中間 1250 點，也就是約 5 秒，通常是為了避開 `filtfilt` 兩端的濾波邊界失真。

### `on_close()`

處理視窗關閉：

- 正在錄製：先正常停止、同步、存檔，再關閉
- 正在停止：等待停止完成
- 正在初始同步：取消同步
- 其他狀態：直接關閉

### `_destroy_window()`

清理 GUI：

- 設定離開旗標
- 取消背景同步
- 取消 Tkinter timer
- 銷毀視窗

### `start()`

啟動整個程式：

- 背景 daemon thread 執行 asyncio／BLE
- 主執行緒執行 Tkinter `mainloop()`

```text
Tkinter 主執行緒 ← Queue → BLE asyncio 執行緒
```

### `async_main()`

BLE 執行緒入口：

1. 保存目前 asyncio loop。
2. 掃描並選擇裝置。
3. 執行連線工作。

### `scan_and_select_device()`

掃描附近 BLE 裝置 8 秒，然後在終端機列出裝置名稱與位址：

```text
[0] DeviceName XX:XX:XX:XX
```

使用者在終端輸入編號選擇裝置，或輸入 `r` 重新掃描。裝置選擇不是在 GUI 裡進行。

## 感測器時間與同步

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

### `_sync_failed(message)`

處理初始同步失敗：

- 狀態回到 `ready`
- 重新啟用按鈕
- 顯示錯誤訊息

### `_one_exchange(burst_id)`

執行一次 NTP 類型的時鐘交換：

```text
p1：PC 發送時間
m2：感測器收到命令的 tick
m3：感測器送出回覆的 tick
p4：PC 收到回覆時間
```

它送出：

```text
SY01 + 2-byte sync_id
```

接著等待對應的 `SR01` 回覆。24-bit sensor tick 發生 rollover 時會交由 `TickUnwrapper` 展開。

### `run_sync_burst(client, count, burst_id, progress=None)`

連續執行多次 `_one_exchange()`：

- 使用 lock 防止多組同步同時執行
- 每次交換間隔由 YAML 設定
- 單次 timeout 不會讓整個 burst 立即失敗
- 可更新 GUI 同步進度

### `_show_sync_progress(done, total)`

在 GUI 顯示同步進度，例如：

```text
同步中 (12/24)
```

### `_initial_sync(...)`

正式錄製前的同步：

- 執行 24 次交換
- 使用低 RTT 的觀測資料建立 clock fit
- 至少需要 6 筆合格結果
- 建立 Unix epoch 與 `perf_counter_ns()` 間的 anchor
- 成功後呼叫 `_activate_recording()`

### `_background_sync_loop()`

錄製期間每 5 秒執行一次，每次做 3 個同步交換，用來追蹤電腦與感測器的時鐘漂移。

### `_final_sync(stop_time)`

停止錄製時：

- 取消背景同步
- 再做 10 次交換
- 將結果加入整體時鐘模型
- 呼叫 `_finish_stop()`

## BLE 連線與通知

### `ble_task()`

BLE 長時間工作迴圈：

1. 連線選定裝置。
2. 重設封包和 tick 狀態。
3. 訂閱 TX notification。
4. 將目前日期時間傳給感測器。
5. 維持連線。
6. 斷線後清理 pending sync。
7. 一秒後自動嘗試重連同一裝置。

### `_connection_lost()`

斷線時：

- 停用 Start 按鈕
- 正在錄製則啟動停止流程
- 正在同步則回報失敗
- 其他狀態顯示 BLE disconnected

### `_clock_lost()`

感測器 tick 出現無法判斷的 rollover／epoch 時：

- 錄製中就停止
- 同步中就取消同步
- 等待新的合法串流

### `notify_handler(sender, data)`

這是最核心的 BLE notification callback，處理兩類資料。

同步回覆 `SR01`：

- 解出 `sync_id`、`m2`、`m3`
- 找到對應的 pending future
- 加入 PC 接收時間 `p4`
- 完成該次同步交換

訊號資料：

- 將 BLE fragment 加入 `raw_buffer`
- 每累積 232 bytes 切成一個封包
- 呼叫 `decode_232_packet()`
- 使用 `expand_packet_ticks()` 產生 13 個 sample tick
- 拒絕時間倒退的封包
- 透過 counter 偵測封包遺失
- 第一次收到合法資料時啟用 Start 按鈕
- 錄製中才把資料放入 GUI／寫檔 queue

### `_stream_ready()`

收到第一個合法 `TS01` 封包後，啟用 Start 按鈕並將狀態顯示為 Ready。

## `sync_config.yaml`

目前同步設定如下：

| 設定 | 用途 |
|---|---|
| `initial_exchanges: 24` | 開始錄製前交換 24 次 |
| `exchange_interval_ms: 50` | 每次交換間隔 50 ms |
| `minimum_initial_accepted: 6` | 至少 6 筆有效觀測 |
| `background_interval_s: 5` | 每 5 秒背景校時 |
| `background_exchanges: 3` | 每次背景校時交換 3 次 |
| `final_exchanges: 10` | 停止前交換 10 次 |
| `response_timeout_ms: 1000` | 單次回覆等待 1 秒 |
| `lowest_rtt_fraction: 0.25` | 優先使用 RTT 最低的 25% 資料建模 |

## 啟動入口

程式啟動入口是：

```python
if __name__ == "__main__":
    BLESensor().start()
```

## 目前已知問題：缺少 `time_sync`

程式匯入了以下 `time_sync` 元件：

```python
TickUnwrapper
SyncObservation
fit_clock
anchor_epoch_ns
expand_packet_ticks
load_sync_config
AmbiguousTickGap
NoSyncObservations
```

但是目前資料夾、上層專案及虛擬環境裡都找不到 `time_sync.py` 或已安裝的 `time_sync` 模組。因此以目前的檔案內容直接啟動，會在 BLE 連線之前因 `ModuleNotFoundError: time_sync` 停止。

從呼叫方式可以判斷，這個缺少的模組負責：

- 展開 24-bit rollover tick
- 將封包首尾 tick 插值成 13 個 sample tick
- 根據低 RTT 觀測建立感測器 tick 到 PC 時間的線性模型
- 將 PC monotonic time 錨定到 Unix epoch
- 載入同步 YAML 設定
