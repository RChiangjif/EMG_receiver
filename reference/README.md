# Reference code

這個目錄保存已被目前架構取代的歷史程式與裝置原始碼，只用來查閱既有協定、
封包格式和裝置行為。

- `exg_program/`：最早的單檔 EXG／ACC 接收程式。
- `exg_program2/`：後續加入 time sync 與診斷流程的舊接收器。
- `firmware/`：本機保存的大型 Nordic firmware／SDK 原始碼封存；此目錄由 Git
  忽略，不隨 repository 發佈。

目前唯一維護、執行與測試的應用程式位於 `src/emg_receiver/`。請勿從目前程式
import `reference/` 內的 module，也不要將這些檔案加入安裝、測試 discovery、韌體
建置或 runtime 路徑。需要修正接收器行為時，應在 `src/emg_receiver/` 實作並測試；
參考副本保持歷史原貌。
