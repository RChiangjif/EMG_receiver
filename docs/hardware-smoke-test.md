# Hardware smoke test

在 WSL2 與 Apple Silicon macOS 各執行一次，保存 session 供比較。

1. 建立原生虛擬環境、執行 `make install`，確認 `python -c "import platform; print(platform.machine())"` 在 Mac 顯示 `arm64`。
2. WSL2 執行 `make attach-usb` 後以 `make run` 啟動；macOS 直接執行 `make run`。確認只監聽 `127.0.0.1`，外部 Host/Origin 請求回覆 403。
3. 開啟 EXG 板，確認頁面由 scanning 進入 connected、TS01 ready、time-sync locked。
4. 等待 10 秒 warm-up；確認波形持續更新、sample counter 沒有非預期 gap。
5. Start/Stop 一次純 EXG session；檢查 `session.json`、`samples.csv`、`time_sync.json`，且 timestamp 單調遞增。
6. 啟用 camera；確認預覽、FPS 與權限錯誤提示。錄一段 session，檢查 MP4 與逐幀 timestamp。
7. 啟用 Hand Gesture (MediaPipe)；確認 camera 依賴自動啟用，OPEN/FIST/OTHER 結果與 CSV 產生。
8. 啟用 Body State；完成一次坐到站，確認波形顯示 `SITTING` 與 `STANDING` 兩種狀態。
9. 檢查 Body State CSV 只有 frame/timestamp，以及 33 組 pose 與 33 組 world 的扁平 raw data 欄位；每組都有獨立的 `x,y,z,visibility,presence` 欄，且沒有狀態、膝角或事件 feature。
10. 啟用 EXG paper/stone；確認它與兩個 MediaPipe 模組並行且沒有第二條 BLE 連線。
11. 錄製中確認外掛按鈕與設定被鎖定；Stop 後恢復。
12. 錄製中關閉 EXG 板；確認 session 標記 `interrupted` 且既有資料仍完成 final clock mapping。
13. 比對 `exg/samples.csv`、`camera/frames.csv` 與 plugin CSV 的 `timestamp_ns` 範圍。

WSL2 額外確認 `usbipd` attach 與 `/dev/video0`；macOS 額外測試拒絕再開啟 Bluetooth/Camera 權限後的提示與恢復流程。
